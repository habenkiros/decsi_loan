"""
Test-only database router: lets one test process play both servers.

Code running inside ``as_role(FRONT, db_alias='front')`` reads and writes the
second test database, so the front and the core keep separate rows exactly as
two real servers would. Installed only while running tests (see settings).
"""

from frontlink.roles import current_db_alias


class SideRouter:
    def db_for_read(self, model, **hints):
        return current_db_alias()

    def db_for_write(self, model, **hints):
        return current_db_alias()

    def allow_relation(self, obj1, obj2, **hints):
        return True

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        return True
