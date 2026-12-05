import unittest

from link import dept


class TestDept(unittest.TestCase):

    def test_local_keeps_legacy_file_name(self):
        self.assertEqual(dept.dept_id('local', 'zcode'), 'zcode')
        self.assertEqual(dept.dept_id('', 'zcode'), 'zcode')
        self.assertEqual(dept.dept_id(None, 'zcode'), 'zcode')

    def test_remote_joins_machine_and_harness(self):
        self.assertEqual(dept.dept_id('OFFICE-PC', 'zcode'), 'OFFICE-PC__zcode')

    def test_split_round_trips(self):
        self.assertEqual(dept.dept_split('zcode'), ('local', 'zcode'))
        self.assertEqual(dept.dept_split('OFFICE-PC__zcode'), ('OFFICE-PC', 'zcode'))

    def test_dept_of_record_defaults(self):
        self.assertEqual(dept.dept_of_record({}), 'zcode')
        self.assertEqual(dept.dept_of_record({'harness': 'wb'}), 'wb')
        self.assertEqual(dept.dept_of_record({'machine': 'OFFICE-PC', 'harness': 'zcode'}),
                         'OFFICE-PC__zcode')
