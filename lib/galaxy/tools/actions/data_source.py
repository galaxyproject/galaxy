import logging

from . import DefaultToolAction

log = logging.getLogger(__name__)


class DataSourceToolAction(DefaultToolAction):
    """Tool action used for Data Source Tools"""

    file_source_uri_discovery_complete = True

    def get_output_name(
        self,
        output,
        dataset=None,
        tool=None,
        on_text=None,
        trans=None,
        incoming=None,
        history=None,
        params=None,
        job_params=None,
    ) -> str:
        # The name the remote server sent, for this output or for all of them, so the job has none to set later.
        incoming = incoming or {}
        name = incoming.get(f"GALAXY|{output.name}|name") or incoming.get("name")
        if name:
            return str(name)
        return super().get_output_name(
            output,
            dataset=dataset,
            tool=tool,
            on_text=on_text,
            trans=trans,
            incoming=incoming,
            history=history,
            params=params,
            job_params=job_params,
        )
