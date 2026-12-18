import random

import pytest
from sqlalchemy import (
    inspect,
    select,
    update,
)

from galaxy import model as m
from galaxy.model.unittest_utils.db_helpers import get_hdca_by_name
from . import MockTransaction
from .. import PRIVATE_OBJECT_STORE_ID


def test_history_update(make_history, make_hda, session):
    """
    Verify the following behavior:
    - history updated due to hda insert
    - history updated due to hda update
    - history NOT updated when hda copied
    """
    h1 = make_history()
    old_update_time = h1.update_time

    hda = make_hda(history=h1, create_dataset=True, sa_session=session)
    # history updated due to hda insert
    assert h1.update_time > old_update_time

    old_update_time = h1.update_time
    hda.name = "new name"
    session.add(hda)
    session.commit()
    # history updated due to hda update
    assert h1.update_time > old_update_time

    old_update_time = h1.update_time
    hda2 = hda.copy()
    assert hda2
    # history NOT updated when hda copied
    assert h1.update_time == old_update_time


def test_ratings(
    make_user,
    make_stored_workflow,
    make_history,
    make_page,
    make_visualization,
    make_hdca,
    make_ldca,
    make_user_item_rating_association,
):
    def _test_rating(assoc_class, item, assoc_class_item_attr_name):
        user = make_user()
        rating = random.randint(0, 100)
        rating_assoc = make_user_item_rating_association(assoc_class, user, item, rating)
        assert rating_assoc.user == user
        assert getattr(rating_assoc, assoc_class_item_attr_name) == item
        assert rating_assoc.rating == rating

    _test_rating(m.StoredWorkflowRatingAssociation, make_stored_workflow(), "stored_workflow")
    _test_rating(m.HistoryRatingAssociation, make_history(), "history")
    _test_rating(m.PageRatingAssociation, make_page(), "page")
    _test_rating(m.VisualizationRatingAssociation, make_visualization(), "visualization")
    _test_rating(m.HistoryDatasetCollectionRatingAssociation, make_hdca(), "dataset_collection")
    _test_rating(m.LibraryDatasetCollectionRatingAssociation, make_ldca(), "dataset_collection")


def test_hda_to_library_dataset_dataset_association(session, make_user, make_history, make_hda, make_library_folder):
    hda = make_hda(create_dataset=True, sa_session=session)
    target_folder = make_library_folder()
    mock_trans = MockTransaction(user=None)

    ldda = hda.to_library_dataset_dataset_association(
        trans=mock_trans,
        target_folder=target_folder,
    )
    assert target_folder.item_count == 1
    assert ldda.id
    assert ldda.library_dataset.id
    assert ldda.library_dataset.library_dataset_dataset_association.id

    new_ldda = hda.to_library_dataset_dataset_association(
        trans=mock_trans, target_folder=target_folder, replace_dataset=ldda.library_dataset
    )
    assert new_ldda.id != ldda.id
    assert new_ldda.library_dataset_id == ldda.library_dataset_id
    assert new_ldda.library_dataset.library_dataset_dataset_association_id == new_ldda.id
    assert len(new_ldda.library_dataset.expired_datasets) == 1
    assert new_ldda.library_dataset.expired_datasets[0] == ldda
    assert target_folder.item_count == 1


def test_hda_to_library_dataset_dataset_association_fails_if_private(
    session, make_user, make_history, make_hda, make_library_folder
):
    hda = make_hda(create_dataset=True, sa_session=session)
    hda.dataset.object_store_id = PRIVATE_OBJECT_STORE_ID
    target_folder = make_library_folder()
    mock_trans = MockTransaction(user=None)

    with pytest.raises(Exception) as exec_info:
        hda.to_library_dataset_dataset_association(
            trans=mock_trans,
            target_folder=target_folder,
        )
    assert m.CANNOT_SHARE_PRIVATE_DATASET_MESSAGE in str(exec_info.value)


def test_collection_get_interface(session, make_hda, make_dataset_collection):
    c = make_dataset_collection(collection_type="list")
    d = make_hda(create_dataset=True, sa_session=session)
    elements = 100
    dces = [
        m.DatasetCollectionElement(collection=c, element=d, element_identifier=f"{i}", element_index=i)
        for i in range(elements)
    ]
    for i in range(elements):
        assert c[i] == dces[i]


def test_collections_in_histories(session, make_dataset_collection, make_dataset_collection_element, make_hdca):
    c = make_dataset_collection(collection_type="pair")
    dce1 = make_dataset_collection_element(collection=c, element_identifier="left")
    dce2 = make_dataset_collection_element(collection=c, element_identifier="right")
    make_hdca(name="foo", collection=c)
    loaded_dataset_collection = get_hdca_by_name(session, "foo").collection

    assert len(loaded_dataset_collection.elements) == 2
    assert loaded_dataset_collection.collection_type == "pair"
    assert loaded_dataset_collection["left"] == dce1
    assert loaded_dataset_collection["right"] == dce2


def test_dataset_action_tuples(
    session,
    make_user,
    make_history,
    make_hda,
    make_role,
    make_dataset_permissions,
    make_dataset_collection,
    make_dataset_collection_element,
):
    role = make_role()
    hda1 = make_hda(create_dataset=True, sa_session=session)
    hda2 = make_hda(create_dataset=True, sa_session=session)
    make_dataset_permissions(action="action1", dataset=hda1.dataset, role=role)
    make_dataset_permissions(action=None, dataset=hda1.dataset, role=role)
    make_dataset_permissions(action="action3", dataset=hda1.dataset, role=role)
    c = make_dataset_collection(collection_type="type1")
    make_dataset_collection_element(collection=c, element=hda1)
    make_dataset_collection_element(collection=c, element=hda2)
    assert c.dataset_action_tuples == [("action1", role.id), ("action3", role.id)]


def test_dataset_dbkeys_and_extensions_summary(
    session, make_hda, make_dataset_collection, make_dataset_collection_element, make_hdca
):
    d1 = make_hda(extension="bam", dbkey="hg19", create_dataset=True, sa_session=session)
    d2 = make_hda(extension="txt", dbkey="hg19", create_dataset=True, sa_session=session)
    c1 = make_dataset_collection(collection_type="paired")
    make_dataset_collection_element(collection=c1, element=d1)
    make_dataset_collection_element(collection=c1, element=d2)

    hdca = make_hdca(collection=c1)
    assert hdca.dataset_dbkeys_and_extensions_summary.dbkeys == {"hg19"}
    assert hdca.dataset_dbkeys_and_extensions_summary.extensions == {"bam", "txt"}


def test_hdca_dbkeys_and_extensions_view_keeps_summary(
    session, make_hda, make_dataset_collection, make_dataset_collection_element, make_hdca
):
    d1 = make_hda(extension="bam", dbkey="hg19", create_dataset=True, sa_session=session)
    c1 = make_dataset_collection(collection_type="list")
    make_dataset_collection_element(collection=c1, element=d1)

    hdca = make_hdca(collection=c1)
    for _ in range(2):
        rval = hdca.to_dict(view="dbkeysandextensions")
        assert rval["dbkey"] == "hg19"
        assert rval["extension"] == "bam"
    assert hdca.dataset_dbkeys_and_extensions_summary[0] == {"hg19"}
    assert hdca.dataset_dbkeys_and_extensions_summary[1] == {"bam"}


def test_populated_optimized_ok(session, make_dataset_collection, make_dataset_collection_element, make_hda):
    c1 = make_dataset_collection(collection_type="paired")
    make_dataset_collection_element(collection=c1, element=make_hda(create_dataset=True, sa_session=session))
    make_dataset_collection_element(collection=c1, element=make_hda(create_dataset=True, sa_session=session))
    assert c1.populated
    assert c1.populated_optimized


def test_populated_optimized_empty_list_list_ok(make_dataset_collection, make_dataset_collection_element):
    c1 = make_dataset_collection(collection_type="list")
    c2 = make_dataset_collection(collection_type="list:list")
    make_dataset_collection_element(collection=c2, element=c1)
    assert c1.populated
    assert c1.populated_optimized
    assert c2.populated
    assert c2.populated_optimized


def test_populated_optimized_list_list_not_populated(make_dataset_collection, make_dataset_collection_element):
    c1 = make_dataset_collection(collection_type="list", populated=False)
    c2 = make_dataset_collection(collection_type="list:list")
    make_dataset_collection_element(collection=c2, element=c1)
    assert not c1.populated
    assert not c1.populated_optimized
    assert not c2.populated
    assert not c2.populated_optimized


def test_default_disk_usage(session, make_user):
    u = make_user()
    u.adjust_total_disk_usage(1, None)
    session.flush()
    user_reload = session.get(m.User, u.id)
    assert user_reload.disk_usage == 1


def test_history_contents(session, make_history, make_hda):
    h1 = make_history()
    d1 = make_hda(history=h1, name="1")
    d2 = make_hda(history=h1, name="2", visible=False, create_dataset=True, sa_session=session)
    d2.dataset.object_store_id = "foobar"
    d3 = make_hda(history=h1, name="3", deleted=True, create_dataset=True, sa_session=session)
    d3.dataset.object_store_id = "three_store"
    d4 = make_hda(history=h1, name="4", visible=False, deleted=True)

    def contents_iter_names(**kwds):
        history = session.get(m.History, h1.id)
        return [h.name for h in history.contents_iter(**kwds)]

    assert contents_iter_names() == ["1", "2", "3", "4"]
    assert contents_iter_names(deleted=False) == ["1", "2"]
    assert contents_iter_names(visible=True) == ["1", "3"]
    assert contents_iter_names(visible=True, object_store_ids=["three_store"]) == ["3"]
    assert contents_iter_names(visible=False) == ["2", "4"]
    assert contents_iter_names(deleted=True, visible=False) == ["4"]
    assert contents_iter_names(deleted=False, object_store_ids=["foobar"]) == ["2"]
    assert contents_iter_names(deleted=False, object_store_ids=["foobar2"]) == []
    assert contents_iter_names(ids=[d1.id, d2.id, d3.id, d4.id]) == ["1", "2", "3", "4"]
    assert contents_iter_names(ids=[d1.id, d2.id, d3.id, d4.id], max_in_filter_length=1) == ["1", "2", "3", "4"]
    assert contents_iter_names(ids=[d1.id, d3.id]) == ["1", "3"]
    assert contents_iter_names(ids=[d1.id, d2.id, d3.id], object_store_ids=["foobar", "three_store"]) == ["2", "3"]
    assert contents_iter_names(
        ids=[d1.id, d2.id, d3.id], object_store_ids=["foobar", "three_store"], max_in_filter_length=1
    ) == ["2", "3"]
    assert contents_iter_names(ids=[d1.id], object_store_ids=["foobar"]) == []


def test_history_content_views(session, make_history, make_hda):
    h1 = make_history()
    make_hda(history=h1, name="1")  # visible, active
    make_hda(history=h1, name="2", visible=False, create_dataset=True, sa_session=session)  # hidden, active
    make_hda(history=h1, name="3", deleted=True, create_dataset=True, sa_session=session)  # visible, deleted
    make_hda(history=h1, name="4", visible=False, deleted=True)  # hidden, deleted

    history = session.get(m.History, h1.id)
    assert [c.name for c in history.active_contents] == ["1"]
    assert [c.name for c in history.visible_contents] == ["1", "3"]
    # all_contents (used by workflow extraction) must include the hidden
    # intermediate "2" that visible_contents drops.
    assert [c.name for c in history.all_contents] == ["1", "2", "3", "4"]


def test_current_galaxy_session(make_user, make_galaxy_session):
    user = make_user()
    galaxy_session = make_galaxy_session(user=user)
    assert user.current_galaxy_session == galaxy_session
    new_galaxy_session = make_galaxy_session()
    user.galaxy_sessions.append(new_galaxy_session)
    assert user.current_galaxy_session == new_galaxy_session


def test_next_hid(make_history):
    h = make_history()
    assert h.hid_counter == 1
    h._next_hid()
    assert h.hid_counter == 2
    h._next_hid(n=3)
    assert h.hid_counter == 5


def test_history_hid_counter_is_expired_after_next_hid_call(make_history):
    h = make_history()
    state = inspect(h)
    assert h.hid_counter == 1
    assert "hid_counter" not in state.unloaded
    assert "id" not in state.unloaded

    h._next_hid()

    assert "hid_counter" in state.unloaded  # this attribute has been expired
    assert "id" not in state.unloaded  # but other attributes have NOT been expired
    assert h.hid_counter == 2  # check this last: this causes this hid_counter to be reloaded


def test_get_display_name(make_ldda, make_hda, make_history, make_library, make_library_folder):

    def assert_display_name_converts_to_unicode(item, name):
        assert isinstance(item.get_display_name(), str)
        assert item.get_display_name() == name

    ldda = make_ldda(name="ldda_name")
    assert_display_name_converts_to_unicode(ldda, "ldda_name")

    hda = make_hda(name="hda_name")
    assert_display_name_converts_to_unicode(hda, "hda_name")

    history = make_history(name="history_name")
    assert_display_name_converts_to_unicode(history, "history_name")

    library = make_library(name="library_name")
    assert_display_name_converts_to_unicode(library, "library_name")

    library_folder = make_library_folder(name="library_folder")
    assert_display_name_converts_to_unicode(library_folder, "library_folder")

    history = make_history(name="Hello₩◎ґʟⅾ")
    assert isinstance(history.name, str)
    assert isinstance(history.get_display_name(), str)
    assert history.get_display_name() == "Hello₩◎ґʟⅾ"


def test_metadata_spec(make_hda):
    metadata = dict(chromCol=1, startCol=2, endCol=3)
    d = make_hda(extension="interval", metadata=metadata)
    assert d.metadata.chromCol == 1
    assert d.metadata.anyAttribute is None
    assert "items" not in d.metadata


def test_job_metrics(make_job):
    job = make_job()
    job.add_metric("gx", "galaxy_slots", 5)
    job.add_metric("system", "system_name", "localhost")

    assert len(job.text_metrics) == 1
    assert job.text_metrics[0].plugin == "system"
    assert job.text_metrics[0].metric_name == "system_name"
    assert job.text_metrics[0].metric_value == "localhost"
    assert len(job.numeric_metrics) == 1
    assert job.numeric_metrics[0].plugin == "gx"
    assert job.numeric_metrics[0].metric_name == "galaxy_slots"
    assert job.numeric_metrics[0].metric_value == 5


def test_task_metrics(make_task):
    task = make_task()
    task.add_metric("foo", "some-name", "some-value")
    big_value = ":".join(f"{i}" for i in range(2000))
    task.add_metric("env", "BIG_PATH", big_value)

    assert len(task.text_metrics) == 2
    assert task.text_metrics[0].plugin == "foo"
    assert task.text_metrics[0].metric_name == "some-name"
    assert task.text_metrics[0].metric_value == "some-value"
    assert task.text_metrics[1].plugin == "env"
    assert task.text_metrics[1].metric_name == "BIG_PATH"
    # Ensure big values truncated
    assert len(task.text_metrics[1].metric_value) <= 1023


def test_ok_to_edit_metadata_ldda_ignores_hda_job_associations(session, make_hda, make_ldda, make_job):
    hda = make_hda(create_dataset=True, sa_session=session)
    ldda = make_ldda(id=hda.id, create_dataset=True, sa_session=session)
    hda_job = make_job()
    hda_job.state = m.Job.states.RUNNING
    hda_job.add_input_dataset("input", hda)
    session.commit()

    assert not hda.ok_to_edit_metadata()
    assert ldda.ok_to_edit_metadata()


@pytest.mark.parametrize("add_association", ["add_input_dataset", "add_output_dataset"])
@pytest.mark.parametrize(
    "job_state, editable",
    [
        (m.Job.states.OK, True),
        (m.Job.states.ERROR, True),
        (m.Job.states.DELETED, True),
        (m.Job.states.SKIPPED, True),
        (m.Job.states.FAILED, True),
        (m.Job.states.NEW, False),
        (m.Job.states.QUEUED, False),
        (m.Job.states.RUNNING, False),
        (m.Job.states.FINISHING, False),
        (m.Job.states.STOPPING, False),
        (m.Job.states.DELETING, False),
    ],
)
def test_ok_to_edit_metadata_depends_on_job_state(session, make_hda, make_job, add_association, job_state, editable):
    hda = make_hda(create_dataset=True, sa_session=session)
    job = make_job()
    job.state = job_state
    getattr(job, add_association)("dataset", hda)
    session.commit()

    assert hda.ok_to_edit_metadata() is editable


@pytest.mark.parametrize("add_association", ["add_input_dataset", "add_output_dataset"])
@pytest.mark.parametrize("external_id, editable", [("4242", False), (None, True)])
def test_ok_to_edit_metadata_stopped_job_locks_only_once_submitted(
    session, make_hda, make_job, add_association, external_id, editable
):
    hda = make_hda(create_dataset=True, sa_session=session)
    job = make_job()
    job.state = m.Job.states.STOPPED
    job.job_runner_external_id = external_id
    getattr(job, add_association)("dataset", hda)
    session.commit()

    assert hda.ok_to_edit_metadata() is editable


@pytest.mark.parametrize("add_association, editable", [("add_input_dataset", True), ("add_output_dataset", False)])
def test_ok_to_edit_metadata_paused_job_locks_only_outputs(session, make_hda, make_job, add_association, editable):
    hda = make_hda(create_dataset=True, sa_session=session)
    job = make_job()
    job.state = m.Job.states.PAUSED
    getattr(job, add_association)("dataset", hda)
    session.commit()

    assert hda.ok_to_edit_metadata() is editable


@pytest.mark.parametrize("external_id", ["4242", None])
@pytest.mark.parametrize("job_state", list(m.Job.states))
def test_job_locks_metadata_in_python_as_in_sql(session, make_job, job_state, external_id):
    job = make_job()
    job.state = job_state
    job.job_runner_external_id = external_id
    session.commit()

    locks_in_sql = session.scalar(select(m.Job.locks_metadata_clause()).where(m.Job.id == job.id))

    assert job.locks_metadata() is locks_in_sql


def test_outputs_of_jobs_reading_lists_running_jobs_in_the_dataset_history(session, make_hda, make_history, make_job):
    history = make_history()
    hda = make_hda(history=history, create_dataset=True, sa_session=session)
    outputs = {}
    for name, job_state, output_state, job_history in [
        ("running", m.Job.states.RUNNING, m.Dataset.states.RUNNING, history),
        ("paused", m.Job.states.PAUSED, m.Dataset.states.PAUSED, history),
        ("cancelled", m.Job.states.DELETING, m.Dataset.states.DISCARDED, history),
        ("deleted with its invocation", m.Job.states.DELETING, m.Dataset.states.RUNNING, history),
        ("in another history", m.Job.states.RUNNING, m.Dataset.states.RUNNING, make_history()),
    ]:
        job = make_job()
        job.history, job.state = job_history, job_state
        job.add_input_dataset("input", hda)
        outputs[name] = make_hda(history=job_history, create_dataset=True, sa_session=session)
        outputs[name].state = output_state
        job.add_output_dataset("output", outputs[name])
    session.commit()

    # Paused jobs read the dataset only once resumed, and a cancelled job's outputs are discarded, so it can be
    # edited meanwhile. A job deleted with its workflow invocation keeps its outputs and may still finish.
    assert sorted(hda.outputs_of_jobs_reading()) == sorted(
        [outputs["running"].id, outputs["deleted with its invocation"].id]
    )


@pytest.mark.parametrize("output_type", ["hda", "ldda"])
@pytest.mark.parametrize("copy_type", ["hda", "ldda"])
def test_ok_to_edit_metadata_copy_of_running_output_is_locked(
    session, make_hda, make_ldda, make_job, output_type, copy_type
):
    make_instance = {"hda": make_hda, "ldda": make_ldda}
    add_output = {"hda": "add_output_dataset", "ldda": "add_output_library_dataset"}
    output = make_instance[output_type](create_dataset=True, sa_session=session)
    copy = make_instance[copy_type](dataset=output.dataset)
    job = make_job()
    job.state = m.Job.states.RUNNING
    getattr(job, add_output[output_type])("output", output)
    session.commit()

    assert not copy.ok_to_edit_metadata()

    job.state = m.Job.states.OK
    session.commit()

    assert copy.ok_to_edit_metadata()


def test_ok_to_edit_metadata_copy_of_running_input_is_editable(session, make_hda, make_job):
    hda = make_hda(create_dataset=True, sa_session=session)
    copy = make_hda(dataset=hda.dataset)
    job = make_job()
    job.state = m.Job.states.RUNNING
    job.add_input_dataset("input", hda)
    session.commit()

    assert not hda.ok_to_edit_metadata()
    assert copy.ok_to_edit_metadata()


@pytest.mark.parametrize("parent_type", ["hda", "ldda"])
@pytest.mark.parametrize(
    "job_state, output_state, editable",
    [
        (m.Job.states.RUNNING, m.Dataset.states.RUNNING, False),
        (m.Job.states.PAUSED, m.Dataset.states.PAUSED, False),
        (m.Job.states.OK, m.Dataset.states.OK, True),
        # Cancelled by the user
        (m.Job.states.DELETING, m.Dataset.states.DISCARDED, True),
        # Deleted with its workflow invocation, so it keeps its outputs and may still finish
        (m.Job.states.DELETING, m.Dataset.states.RUNNING, False),
    ],
)
def test_ok_to_edit_metadata_conversion_read_by_job(
    session, make_hda, make_ldda, make_job, parent_type, job_state, output_state, editable
):
    make_parent = {"hda": make_hda, "ldda": make_ldda}[parent_type]
    parent = make_parent(create_dataset=True, sa_session=session)
    converted = make_hda(create_dataset=True, sa_session=session)
    session.add(m.ImplicitlyConvertedDatasetAssociation(parent=parent, dataset=converted, file_type="tabular"))
    job = make_job()
    job.state = job_state
    job.add_input_dataset("input", converted)
    output = make_hda(create_dataset=True, sa_session=session)
    output.state = output_state
    job.add_output_dataset("output", output)
    session.commit()

    assert parent.ok_to_edit_metadata() is editable


def test_ok_to_edit_metadata_ignores_cleared_conversion(session, make_hda, make_job):
    parent = make_hda(create_dataset=True, sa_session=session)
    converted = make_hda(create_dataset=True, sa_session=session)
    session.add(
        m.ImplicitlyConvertedDatasetAssociation(parent=parent, dataset=converted, file_type="tabular", deleted=True)
    )
    job = make_job()
    job.state = m.Job.states.PAUSED
    job.add_input_dataset("input", converted)
    session.commit()

    assert parent.ok_to_edit_metadata()


@pytest.mark.parametrize("add_association", ["add_input_library_dataset", "add_output_library_dataset"])
def test_ok_to_edit_metadata_ldda_in_use(session, make_ldda, make_job, add_association):
    ldda = make_ldda(create_dataset=True, sa_session=session)
    job = make_job()
    job.state = m.Job.states.RUNNING
    getattr(job, add_association)("dataset", ldda)
    session.commit()

    assert not ldda.ok_to_edit_metadata()

    job.state = m.Job.states.OK
    session.commit()

    assert ldda.ok_to_edit_metadata()


PAUSE_MESSAGE = "Execution of this dataset's job is paused"


def test_job_info_follows_the_info_of_outputs_and_copies(session, make_job, make_history, make_hda, make_ldda):
    job = make_job()
    output = make_hda(history=make_history(), create_dataset=True, sa_session=session, info="my info")
    job.add_output_dataset("out_file1", output)
    library_output = make_ldda(create_dataset=True, sa_session=session)
    job.add_output_library_dataset("out_file2", library_output)
    copy = output.copy()
    copy.info = "info of the copy"

    job.show_info(PAUSE_MESSAGE)

    assert (job.info, output.info, library_output.info, copy.info) == (
        PAUSE_MESSAGE,
        f"my info\n{PAUSE_MESSAGE}",
        PAUSE_MESSAGE,
        f"info of the copy\n{PAUSE_MESSAGE}",
    )


def test_job_info_follows_info_edited_since_the_output_was_loaded(session, make_job, make_history, make_hda):
    job = make_job()
    output = make_hda(history=make_history(), create_dataset=True, sa_session=session, info="info at load")
    job.add_output_dataset("out_file1", output)
    session.commit()
    assert output.info == "info at load"
    # Edited by another request
    session.execute(
        update(m.HistoryDatasetAssociation)
        .where(m.HistoryDatasetAssociation.id == output.id)
        .values(info="my info")
        .execution_options(synchronize_session=False)
    )

    job.show_info(PAUSE_MESSAGE)

    assert output.info == f"my info\n{PAUSE_MESSAGE}"


def test_job_info_replaces_the_previous_job_info_on_outputs(session, make_job, make_history, make_hda):
    job = make_job()
    output = make_hda(history=make_history(), create_dataset=True, sa_session=session, info="my info")
    job.add_output_dataset("out_file1", output)
    job.show_info("Resubmitted because the job ran out of memory.")

    job.show_info("Resubmitted because the job ran out of time.")

    assert output.info == "my info\nResubmitted because the job ran out of time."


def test_resume_removes_the_pause_message_and_keeps_edited_info(session, make_job, make_history, make_hda, make_ldda):
    job = make_job()
    output = make_hda(history=make_history(), create_dataset=True, sa_session=session)
    job.add_output_dataset("out_file1", output)
    library_output = make_ldda(create_dataset=True, sa_session=session)
    job.add_output_library_dataset("out_file2", library_output)
    copy = output.copy()
    job.show_info(PAUSE_MESSAGE)
    job.state = m.Job.states.PAUSED
    output.state = m.Dataset.states.PAUSED
    # Edited while the job was paused
    output.info = f"my info\n{PAUSE_MESSAGE}"

    job.resume()

    assert (job.state, job.info, output.info, library_output.info, copy.info) == (
        m.Job.states.NEW,
        None,
        "my info",
        None,
        None,
    )


LONG_INFO = "x" * 220


@pytest.mark.parametrize(
    "info, message, shown, cleared",
    [
        pytest.param("my info\n", PAUSE_MESSAGE, f"my info\n{PAUSE_MESSAGE}", "my info", id="trailing newline"),
        pytest.param(LONG_INFO, PAUSE_MESSAGE, LONG_INFO, LONG_INFO, id="message not fitting after the info"),
        pytest.param("y" * 255, PAUSE_MESSAGE, "y" * 255, "y" * 255, id="info filling the column"),
        pytest.param(None, "z" * 300, "z" * 255, None, id="message longer than the column"),
    ],
)
def test_job_info_shown_and_cleared_within_the_info_column(
    session, make_job, make_history, make_hda, info, message, shown, cleared
):
    job = make_job()
    output = make_hda(history=make_history(), create_dataset=True, sa_session=session, info=info)
    job.add_output_dataset("out_file1", output)

    job.show_info(message)
    session.commit()
    session.refresh(output)
    info_shown = output.info
    job.clear_info()
    session.commit()
    session.refresh(output)

    assert (info_shown, output.info) == (shown, cleared)


def test_clearing_job_info_keeps_text_added_after_it(session, make_job, make_history, make_hda):
    job = make_job()
    output = make_hda(history=make_history(), create_dataset=True, sa_session=session, info="my info")
    job.add_output_dataset("out_file1", output)
    job.show_info(PAUSE_MESSAGE)
    output.info = f"my info\n{PAUSE_MESSAGE}\nmore info"

    job.clear_info()

    assert output.info == f"my info\n{PAUSE_MESSAGE}\nmore info"


def _loaded_paused_job_and_dependent(session, make_job, make_history, make_hda):
    """Return a paused job, its output, a paused job reading it and that job's output, all loaded as paused."""
    history = make_history()
    root, dependent = make_job(), make_job()
    root_output = make_hda(history=history, create_dataset=True, sa_session=session)
    root.add_output_dataset("out_file1", root_output)
    dependent.add_input_dataset("input1", root_output)
    dependent_output = make_hda(history=history, create_dataset=True, sa_session=session)
    dependent.add_output_dataset("out_file1", dependent_output)
    root.state = dependent.state = m.Job.states.PAUSED
    root_output.state = dependent_output.state = m.Dataset.states.PAUSED
    session.commit()
    assert {root.state, dependent.state, root_output.state, dependent_output.state} == {m.Job.states.PAUSED}
    return root, dependent, dependent_output


def _set_state_behind_the_session(session, model, row_id, state):
    session.execute(
        update(model).where(model.id == row_id).values(state=state).execution_options(synchronize_session=False)
    )


def test_resume_leaves_jobs_another_resume_already_moved_on(session, make_job, make_history, make_hda):
    root, dependent, _ = _loaded_paused_job_and_dependent(session, make_job, make_history, make_hda)
    # Another resume resumed both, and the handler queued the dependent job.
    _set_state_behind_the_session(session, m.Job, root.id, m.Job.states.NEW)
    _set_state_behind_the_session(session, m.Job, dependent.id, m.Job.states.QUEUED)

    root.resume()

    assert session.scalar(select(m.Job.state).where(m.Job.id == dependent.id)) == m.Job.states.QUEUED


def test_resume_keeps_the_outputs_of_a_dependent_job_cancelled_meanwhile(session, make_job, make_history, make_hda):
    root, dependent, dependent_output = _loaded_paused_job_and_dependent(session, make_job, make_history, make_hda)
    # The user cancelled the dependent job.
    _set_state_behind_the_session(session, m.Job, dependent.id, m.Job.states.DELETED)
    _set_state_behind_the_session(session, m.Dataset, dependent_output.dataset_id, m.Dataset.states.DISCARDED)

    root.resume()

    dataset_state = select(m.Dataset.state).where(m.Dataset.id == dependent_output.dataset_id)
    assert session.scalar(dataset_state) == m.Dataset.states.DISCARDED


def test_resume_clears_output_info_equal_to_the_job_info(session, make_job, make_history, make_hda):
    job = make_job()
    job.state, job.info = m.Job.states.PAUSED, PAUSE_MESSAGE
    output = make_hda(history=make_history(), create_dataset=True, sa_session=session, info=PAUSE_MESSAGE)
    output.state = m.Dataset.states.PAUSED
    job.add_output_dataset("out_file1", output)

    job.resume()

    assert output.info is None


def test_resume_of_job_paused_without_info_clears_the_info_of_outputs(session, make_job, make_history, make_hda):
    job = make_job()
    job.state = m.Job.states.PAUSED
    output = make_hda(history=make_history(), create_dataset=True, sa_session=session, info=PAUSE_MESSAGE)
    output.state = m.Dataset.states.PAUSED
    job.add_output_dataset("out_file1", output)
    copy = output.copy()

    job.resume()

    assert (output.info, copy.info) == (None, None)


def test_state_change_keeps_the_info_of_outputs(session, make_job, make_history, make_hda):
    job = make_job()
    output = make_hda(history=make_history(), create_dataset=True, sa_session=session, info="my info")
    job.add_output_dataset("out_file1", output)
    job.show_info("Resubmitted because the job ran out of memory.")
    session.commit()
    output.info = "edited after the resubmission"
    session.commit()

    job.state = m.Job.states.RUNNING
    job.update_output_states(supports_skip_locked=False)
    session.commit()
    session.refresh(output)

    assert output.info == "edited after the resubmission"
