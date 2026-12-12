from hermes_cli.kanban_db_dispatch import _is_collective_outage_error as f


def test_collective_outage_errors_are_not_systemic():
    assert f("pid 1 exited with code 130 [owner admission settled interrupted]")
    assert f("Kanban owner refused: Gateway inaccessible: service_identity_unverified")


def test_real_card_defects_still_systemic():
    assert not f("Traceback: KeyError 'foo' in worker")
    assert not f("")
