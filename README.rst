======
mudbug
======

Reads tables from Microsoft Access ``.mdb`` files in Python, using the
command-line programs of `mdb-tools`_.

You need Python 2.7 and mdb-tools 0.9 or newer. Python 3 doesn't work yet.

Usage
=====

List the fields that aren't text, then read the table::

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

The tests read the sample databases of the mdb-tools project::

    git clone https://github.com/mdbtools/mdbtestdata.git /tmp/mdbtestdata
    MDBTESTDATA=/tmp/mdbtestdata PYTHONPATH=. python2.7 tests/test_mdbobjects.py

.. _mdb-tools: https://github.com/mdbtools/mdbtools
