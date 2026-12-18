"""Tests against the Northwind sample database. See README.rst for setup."""

import os
import shutil
import tempfile
import unittest
from datetime import datetime
from subprocess import CalledProcessError

from mudbug.mdbobjects import Mdb, Row, Table

NORTHWIND = os.path.join(os.environ['MDBTESTDATA'], 'data', 'nwind.mdb')


class Order(Row):
    int_fields = 'OrderID',
    datetime_fields = 'OrderDate', 'ShippedDate',


class MdbTest(unittest.TestCase):
    def test_dates_are_read(self):
        orders = Table(Mdb(NORTHWIND), 'Orders', Order).rows
        self.assertEqual(len(orders), 830)
        self.assertEqual(
            [order.OrderID for order in orders if order.OrderDate is None], [])
        by_id = dict((order.OrderID, order) for order in orders)
        self.assertEqual(by_id[10330].OrderDate, datetime(1994, 11, 16))

    def test_empty_date_is_none(self):
        orders = Table(Mdb(NORTHWIND), 'Orders', Order).rows
        self.assertEqual(
            len([order for order in orders if order.ShippedDate is None]), 21)

    def test_time_of_day_is_read(self):
        # The sample database has no times of day, so this uses a literal row.
        order = Order({'OrderID': '1', 'ShippedDate': '',
                       'OrderDate': '1994-11-16 09:30:05'})
        self.assertEqual(order.OrderDate, datetime(1994, 11, 16, 9, 30, 5))

    def test_table_name_with_space(self):
        tables = Mdb(NORTHWIND).tables
        self.assertTrue('Order Details' in tables)
        self.assertFalse('Details' in tables)
        self.assertEqual(len(tables['Order Details'].rows), 2155)

    def test_names_do_not_reach_the_shell(self):
        directory = tempfile.mkdtemp()
        try:
            marker = os.path.join(directory, 'marker')
            path = os.path.join(directory, 'north wind $HOME.mdb')
            shutil.copy(NORTHWIND, path)
            self.assertEqual(len(Mdb(path).tables['Orders'].rows), 830)
            table = Table(Mdb(NORTHWIND), '$(touch "%s")' % marker)
            self.assertRaises(CalledProcessError, lambda: table.rows)
            self.assertFalse(os.path.exists(marker))
        finally:
            shutil.rmtree(directory)

    def test_missing_file_is_an_error(self):
        self.assertRaises(CalledProcessError, Mdb, '/nonexistent.mdb')
        self.assertRaises(CalledProcessError, Mdb, '--version')


if __name__ == '__main__':
    unittest.main()
