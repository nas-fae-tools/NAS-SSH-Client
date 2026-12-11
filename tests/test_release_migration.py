"""The first neutral-protocol release needs explicit manual migration coverage."""
import unittest
from types import SimpleNamespace

from release_upgrade_matrix import migration_required


class ReleaseMigrationTests(unittest.TestCase):
    def setUp(self):
        self.updater = SimpleNamespace(PRODUCT='nas-ssh-client',
            parse_version=lambda value: tuple(map(int, value.split('.'))))
        self.new = {'product': 'nas-ssh-client'}

    def test_old_official_rejection_is_a_manual_migration(self):
        self.assertTrue(migration_required(self.updater, '2.37', self.new, False))

    def test_legacy_release_matrix_keeps_real_automatic_upgrades(self):
        self.assertFalse(migration_required(self.updater, '2.23', {'product': 'ugreen-nas-ssh-client'}, True))

    def test_post_boundary_clients_must_accept_new_signed_protocol(self):
        self.assertFalse(migration_required(self.updater, '2.38', self.new, True))
        with self.assertRaises(AssertionError):
            migration_required(self.updater, '2.38', self.new, False)

    def test_unexpected_old_acceptance_is_not_silently_skipped(self):
        with self.assertRaises(AssertionError):
            migration_required(self.updater, '2.37', self.new, True)
