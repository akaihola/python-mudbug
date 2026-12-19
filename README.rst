======
mudbug
======

Mudbug reads Microsoft Access ``.mdb`` files using `mdb-tools`_.

* Read VBA source with Python 3.10 or newer and the optional ``vba`` extra.
  The VBA reader was tested with mdb-tools 1.0.1.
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
compiled-only projects or form and report layouts.

Deleted rows or stale pages can make the storage checks fail.
In that case, try a compacted copy and keep the original unchanged.

Why read pages directly? In the samples, ``mdb-export -b hex`` from
mdb-tools 1.0.1 truncated Jet 3 blocks and returned empty Jet 4 blocks.
Mudbug checks block IDs against the catalogue and reconstructs the
embedded file in memory. It uses `olefile`_ and `oletools`_ to read the
project directory and decode each module.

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
The public tests lack a real Jet 4 sample with this VBA storage layout.

Run the table tests separately on Python 2.7::

    PYTHONPATH=. python2.7 tests/test_mdbobjects.py

.. _mdb-tools: https://github.com/mdbtools/mdbtools
.. _olefile: https://pypi.org/project/olefile/
.. _oletools: https://pypi.org/project/oletools/
