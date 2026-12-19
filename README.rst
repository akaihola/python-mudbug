======
mudbug
======

Mudbug reads Microsoft Access ``.mdb`` files using `mdb-tools`_.

* Read VBA source with Python 3.10 or newer and the optional ``vba`` extra.
  The VBA reader was tested with mdb-tools 1.0.1.
* Read Access 2000 form and report layouts with Python 3.10 or newer and
  the optional ``layouts`` extra. Layout extraction was tested with
  mdb-tools 1.0.1.
* Read tables with Python 2.7 and mdb-tools 0.9 or newer.
  The table reader needs no extra Python dependencies.

Read VBA source
===============

Install from this checkout in a Python 3 virtual environment::

    python -m pip install '.[vba]'

Read the modules into memory and list their names and line counts::

    from mudbug.vba import read_modules

    modules = read_modules("nwind.mdb")
    for name, source in modules.items():
        print(name, len(source.splitlines()))

The dictionary maps original module names to Unicode text, including
attributes and line endings. It includes VBA attached to forms and reports.
For example, ``modules["Form_Orders"]`` contains the Northwind order form's
code. Mudbug never runs VBA and writes no source files.

Use a trusted, unchanged local copy. Mudbug reads the catalogue and storage
pages separately. It reads Jet 3 and Jet 4 files with the
``MSysAccessObjects`` layouts covered by the tests. It raises
``mudbug.vba.VbaError`` for unsupported layouts or inconsistent projects.
It does not support ``MSysAccessStorage``, ``.accdb``, encrypted files,
or compiled-only projects.

Deleted rows or stale pages can make the storage checks fail.
In that case, try a compacted copy and keep the original unchanged.

Why read pages directly? In the samples, ``mdb-export -b hex`` from
mdb-tools 1.0.1 truncated Jet 3 blocks and returned empty Jet 4 blocks.
Mudbug checks block IDs against the catalogue and reconstructs the
embedded file in memory. It uses `olefile`_ and `oletools`_ to read the
project directory and decode each module.

Read form and report layouts
============================

Install layout support in a Python 3 virtual environment on Linux.

.. code-block:: console

    python -m pip install '.[layouts]'

``read_layouts`` returns separate dictionaries of forms and reports, keyed by
original name. It reads a local copy in place and leaves the database unchanged.
It never runs VBA, evaluates expressions, or opens linked databases.

.. code-block:: python

    from mudbug.layouts import read_layouts

    database = read_layouts("orders.mdb")
    for design in database.forms.values():
        print(design.name, design.properties.get("RecordSource"), design.issues)
        for section in design.sections:
            print(section.type_name, section.name, section.properties.get("Height"))
            for control in section.children:
                print(control.type_name, control.name, control.properties.get("Left"))

``sections`` follows the stored order. Each section's ``children`` holds its
controls. Follow ``children`` recursively for attached labels, option group
members, and tab pages. ``defaults`` holds control templates by numeric type ID.
Those values stay on the templates. ``group_levels`` holds report grouping nodes
in stored order. ``other_nodes`` keeps unclassified top-level nodes and their
children.

``properties`` uses Access property names. Geometry uses the stored twip values
for ``Left``, ``Top``, ``Width`` and ``Height`` where available. Captions and
bindings use keys such as ``Caption``, ``RecordSource`` and ``ControlSource``.
The reader preserves explicit zeroes and empty strings. An absent key means the
value was absent or the reader could not identify it. Use ``.get()`` to receive
``None`` for absent keys. Some designs store dimensions only on a control
template. The reader leaves that inheritance to the caller. Nodes expose
``type_id`` even when ``type_name`` is unknown. Unmapped properties keep their
raw IDs in ``unmapped_properties``. The raw values are integers or bytes, with
``None`` for a Boolean flag that differs from its default.

This reader supports version 19 design Blobs in Jet 4 ``.mdb`` files with
``MSysAccessObjects`` storage. It reads the base Blob. It omits newer properties
in ``BlobDelta``, and keeps each design's bindings as text. The report group
level binding and the group header and footer mappings are inferred from older
reports. The public layout fixtures lack those groups. ObjectFrame,
CustomControl and EmptyCell keep their raw properties and report an issue.
Their names and geometry have no verified mappings.

An unreadable or unsupported design has an entry with ``issues`` and an empty
section list. For example, the reader rejects a design with repeated property
IDs. A readable design can also have issues, such as unknown node types.
Invalid storage or directory data raises ``mudbug.layouts.LayoutError``.
This includes some directory entries whose stored lengths disagree with their
Unicode names. Access 97, other design Blob versions, ``MSysAccessStorage`` and
``.accdb`` are outside the supported format.

The Blob format and property mappings build on `JetDB 0.4.0`_ under its MIT
license. Mudbug reads the tree directly in Python.

Read tables
===========

List the fields that aren't text, then read the table on Python 2.7::

    from mudbug.mdbobjects import Mdb, Row, Table

    class Order(Row):
        int_fields = 'OrderID',
        datetime_fields = 'OrderDate', 'ShippedDate',

    database = Mdb('nwind.mdb')
    print database.tables.keys()

    for order in Table(database, 'Orders', Order).rows:
        print order.OrderID, order.OrderDate

An empty or unreadable number or date becomes ``None``. Tables with binary
columns, such as pictures, aren't supported.

Tests
=====

Get the public mdb-tools samples::

    git clone https://github.com/mdbtools/mdbtestdata.git /tmp/mdbtestdata
    export MDBTESTDATA=/tmp/mdbtestdata

In the Python 3 environment with the ``vba`` extra installed, run::

    python -m pip install pytest
    python -m pytest tests/test_vba.py

The tests use Northwind for Jet 3. They also repack its project into
synthetic Jet 4 pages and simulate the catalogue queries for those pages.
The VBA tests lack a real Jet 4 sample with this storage layout.

To compare Access 2000 layouts with the matching Access exports, get the public
JetDB fixtures and run the layout tests with ``pytest-kwparametrize`` installed.

.. code-block:: console

    git clone --depth 1 --branch v0.4.0 https://github.com/dominion525/jetdb.git /tmp/jetdb
    export JETDB_TESTDATA=/tmp/jetdb/testdata
    python -m pip install '.[layouts]' pytest pytest-kwparametrize
    python -m pytest tests/test_layouts.py

Microsoft 365 Access saved and exported those public layout fixtures. For an
additional check, extract ``qbf2k.mdb`` from the sample published for the original
`Access 2000 application`_. Set ``QBF2K_MDB`` to the extracted database and rerun
the layout tests. The sample has one supported version 19 design. Its older
version 17 design reports an issue.

.. code-block:: console

    curl -fL 'https://download.microsoft.com/download/access2000/sample/1.0/win98me/en-us/qbf2k.exe' -o /tmp/Qbf2k.exe
    7z e -so /tmp/Qbf2k.exe qbf2k.mdb > /tmp/qbf2k.mdb
    QBF2K_MDB=/tmp/qbf2k.mdb python -m pytest tests/test_layouts.py

Run the table tests separately on Python 2.7::

    PYTHONPATH=. python2.7 tests/test_mdbobjects.py

.. _mdb-tools: https://github.com/mdbtools/mdbtools
.. _olefile: https://pypi.org/project/olefile/
.. _oletools: https://pypi.org/project/oletools/
.. _JetDB 0.4.0: https://github.com/dominion525/jetdb/blob/v0.4.0/docs/form-design.md
.. _Access 2000 application: https://mskb.pkisolutions.com/kb/262099
