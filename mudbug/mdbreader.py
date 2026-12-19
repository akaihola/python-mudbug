from io import BytesIO
from subprocess import check_output


def mdb_action(action, mdbpath, table=None, options=(), stderr=None):
    """Run an mdb-tools command and return its output as a file object.

    The arguments don't go through a shell, so paths and table names may
    contain spaces and shell characters. The '--' keeps a name that starts
    with a dash from being read as an option. A failing command raises an exception.
    """
    command = ['mdb-' + action] + list(options) + ['--', mdbpath]
    if table is not None:
        command.append(table)
    return BytesIO(check_output(command, stderr=stderr))
