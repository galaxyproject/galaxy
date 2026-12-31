"""
Controller to handle communication of tools of type data_source_async
"""

import logging
from typing import cast
from urllib.parse import urlencode

from galaxy import web
from galaxy.files.uris import ValidatingSession
from galaxy.model import (
    History,
    HistoryDatasetAssociation,
)
from galaxy.tool_util.parser.output_objects import ToolOutput
from galaxy.tools import DataSourceTool
from galaxy.util import (
    DEFAULT_SOCKET_TIMEOUT,
    Params,
    requests,
    safe_str_cmp,
    unicodify,
)
from galaxy.util.hash_util import hmac_new
from galaxy.web import url_for
from galaxy.webapps.base.controller import BaseUIController
from galaxy.webapps.base.webapp import GalaxyWebTransaction

log = logging.getLogger(__name__)


class ASync(BaseUIController):
    @web.expose
    def default(self, trans: GalaxyWebTransaction, tool_id=None, data_id=None, data_secret=None, **kwd):
        """Catches the tool id and redirects as needed"""
        return self.index(trans, tool_id=tool_id, data_id=data_id, data_secret=data_secret, **kwd)

    @web.expose
    def index(self, trans: GalaxyWebTransaction, tool_id=None, data_secret=None, **kwd):
        """Manages ascynchronous connections"""

        if tool_id is None:
            return "tool_id argument is required"
        tool_id = str(tool_id)

        # redirect to main when getting no parameters
        if not kwd:
            return trans.response.send_redirect("/index")

        params = Params(kwd, sanitize=False)
        data_id = params.data_id

        log.debug(f"async dataid -> {data_id}")
        trans.log_event(f"Async dataid -> {str(data_id)}")

        # initialize the tool
        toolbox = self.get_toolbox()
        tool = toolbox.get_tool(tool_id)
        if not tool:
            trans.response.set_content_type("text/plain; charset=UTF-8")
            return f"Tool with id {tool_id} not found"
        tool = cast(DataSourceTool, toolbox.materialize_tool(tool, reason="execution"))

        if data_id:
            #
            # we have an incoming data_id
            #
            # every answer to a data source callback is a plain text message
            trans.response.set_content_type("text/plain; charset=UTF-8")
            data = trans.sa_session.query(HistoryDatasetAssociation).get(data_id)

            if not data:
                return f"Data {data_id} does not exist or has already been deleted"
            # only the data source that was given the secret of this dataset may report on it,
            # and only through an asynchronous data source tool
            if tool.tool_type != "data_source_async" or not safe_str_cmp(
                hmac_new(trans.app.config.tool_secret, f"{data.id}:{data.history_id}"), data_secret or ""
            ):
                return f"You do not have permission to alter data {data_id}."
            if data.state in data.dataset.terminal_states:
                log.debug(f"Tool {tool.id}: execution stopped as data {data_id} has entered terminal state prematurely")
                trans.log_event(
                    f"Tool {tool.id}: execution stopped as data {data_id} has entered terminal state prematurely"
                )
                return f"Data {data_id} has finished processing before job could be completed"

            # map params from the tool's <request_param_translation> section;
            # ignore any other params that may have been passed by the remote
            # server with the exception of STATUS and URL;
            # if name, info, dbkey and data_type are not handled via incoming params,
            # use the metadata from the already existing dataset;
            # preserve original params under nested dict
            params_dict = dict(
                STATUS=params.STATUS,
                URL=params.URL,
                name=data.name,
                info=data.info,
                dbkey=data.dbkey,
                data_type=data.ext,
                incoming_request_params=params.__dict__.copy(),
            )
            if tool.input_translator:
                tool.input_translator.translate(params)
                tool_declared_params = {
                    translator.galaxy_name for translator in tool.input_translator.param_trans_dict.values()
                }
                for param in params:
                    if param in tool_declared_params or not tool.wants_params_cleaned:
                        params_dict[param] = params.get(param, None)
            if not params_dict.get("URL"):
                return f"No URL parameter was submitted for data {data_id}"

            STATUS = params_dict.get("STATUS")

            if STATUS == "OK":
                key = hmac_new(trans.app.config.tool_secret, f"{data.id}:{data.history_id}")
                if key != data_secret:
                    return f"You do not have permission to alter data {data_id}."
                if not params_dict.get("GALAXY_URL"):
                    # provide a fallback for GALAXY_URL
                    params_dict["GALAXY_URL"] = f"{trans.request.url_path}/async/{tool_id}/{data.id}/{key}"
                # push the job into the queue
                data.state = data.blurb = data.states.RUNNING
                log.debug(f"executing tool {tool.id}")
                trans.log_event(f"Async executing tool {tool.id}", tool_id=tool.id)

                # Assume there is exactly one output file possible
                TOOL_OUTPUT_TYPE = None
                for key, obj in tool.outputs.items():
                    if isinstance(obj, ToolOutput):
                        TOOL_OUTPUT_TYPE = obj.format
                        params_dict[key] = data.id
                        break
                if TOOL_OUTPUT_TYPE is None:
                    raise Exception("Error: ToolOutput object not found")

                original_history = trans.sa_session.query(History).get(data.history_id)
                # enqueue() commits the job together with its handler.
                job, *_ = tool.execute(trans, incoming=params_dict, history=original_history, flush_job=False)
                trans.app.job_manager.enqueue(job, tool=tool)
            else:
                log.debug(f"async error -> {STATUS}")
                trans.log_event(f"Async error -> {STATUS}")
                data.state = data.blurb = "error"
                data.info = f"Error -> {STATUS}"
                # A dataset in the error state needs a size
                data.set_size()

            trans.sa_session.commit()

            return f"Data {data_id} with status {STATUS} received. OK"
        else:
            # no data_id must be parameter submission
            #
            # create new dataset, put it into running state,
            # send request for data to remote server and see if the response
            # ends in ok;
            # the request that's getting sent goes to the URL found in
            # params.URL or, in its absence, to the one found as the value of
            # the "action" attribute of the data source tool's "inputs" tag.
            # Included in the request are the parameters:
            # - data_id, which indicates to the remote server that Galaxy is
            #   ready to accept data
            # - GALAXY_URL, which takes the form:
            #   {base_url}/async/{tool_id}/{data_id}/{data_secret}, and which
            #   when used by the remote server to send a data download link,
            #   will trigger the if branch above.
            if tool.tool_type != "data_source_async":
                # other tools have no remote site to submit to
                trans.response.set_content_type("text/plain; charset=UTF-8")
                return f"Tool with id {tool_id} not found"
            GALAXY_TYPE = None
            if params.data_type:
                GALAXY_TYPE = params.data_type
            elif params.galaxyFileFormat == "wig":  # this is an undocumented legacy special case
                GALAXY_TYPE = "wig"
            elif params.GALAXY_TYPE:
                GALAXY_TYPE = params.GALAXY_TYPE
            else:
                # Assume there is exactly one output
                outputs_count = 0
                for obj in tool.outputs.values():
                    if isinstance(obj, ToolOutput):
                        GALAXY_TYPE = obj.format
                        outputs_count += 1
                if outputs_count > 1:
                    raise Exception("Error: the tool should have just one output")

            if GALAXY_TYPE is None:
                raise Exception("Error: ToolOutput object not found")

            GALAXY_NAME = params.name or params.GALAXY_NAME or f"{tool.name} query"
            GALAXY_INFO = params.info or params.GALAXY_INFO or params.galaxyDescription or ""
            GALAXY_BUILD = params.dbkey or params.GALAXY_BUILD or params.galaxyFreeze or "?"

            # data = datatypes.factory(ext=GALAXY_TYPE)()
            # data.ext   = GALAXY_TYPE
            # data.name  = GALAXY_NAME
            # data.info  = GALAXY_INFO
            # data.dbkey = GALAXY_BUILD
            # data.state = jobs.JOB_OK
            # history.datasets.add_dataset( data )

            data = HistoryDatasetAssociation(create_dataset=True, sa_session=trans.sa_session, extension=GALAXY_TYPE)
            trans.app.security_agent.set_all_dataset_permissions(
                data.dataset, trans.app.security_agent.history_get_default_permissions(trans.history)
            )
            data.name = GALAXY_NAME
            data.dbkey = GALAXY_BUILD
            data.info = GALAXY_INFO
            trans.sa_session.add(
                data
            )  # Need to add data to session before setting state (setting state requires that the data object is in the session, but this may change)
            data.state = data.states.NEW
            trans.history.add_dataset(data, genome_build=GALAXY_BUILD)
            trans.sa_session.add(trans.history)
            trans.sa_session.commit()
            # Need to explicitly create the file
            assert data.dataset is not None
            assert data.dataset.object_store is not None
            data.dataset.object_store.create(data.dataset)
            trans.log_event(f"Added dataset {data.id} to history {trans.history.id}", tool_id=tool_id)

            try:
                key = hmac_new(trans.app.config.tool_secret, f"{data.id}:{data.history_id}")
                galaxy_url = f"{trans.request.url_path}/async/{tool_id}/{data.id}/{key}"
                params.update({"GALAXY_URL": galaxy_url})
                params.update({"data_id": data.id})

                # Use provided URL or fallback to tool action
                url = params.URL or tool.action
                # Does url already have query params?
                if "?" in url:
                    url_join_char = "&"
                else:
                    url_join_char = "?"
                url = f"{url}{url_join_char}{urlencode(params.flatten())}"
                log.debug(f"connecting to -> {url}")
                trans.log_event(f"Async connecting to -> {url}")
                session: requests.Session = ValidatingSession(trans.app.config.fetch_url_allowlist_ips)
                with session:
                    text = session.get(url, timeout=DEFAULT_SOCKET_TIMEOUT).text.strip()
                if not text.endswith("OK"):
                    raise Exception(text)
                data.state = data.blurb = data.states.RUNNING
            except Exception as e:
                data.info = unicodify(e)
                data.set_size()
                data.state = data.blurb = data.states.ERROR

            trans.sa_session.commit()

        # Return the user to the Galaxy SPA; the frontend surfaces a toast
        # based on the `notification` query parameter.
        return trans.response.send_redirect(url_for("/?notification=tool-submitted"))
