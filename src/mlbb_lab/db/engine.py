from sqlalchemy import create_engine

from mlbb_lab.settings import Settings


def make_engine(settings: Settings):
    return create_engine(settings.db_url(), pool_pre_ping=True, hide_parameters=True)
