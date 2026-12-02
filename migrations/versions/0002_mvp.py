"""Add patch changes and current catalog features for Hero Finder."""

from alembic import op

revision = "0002_mvp"
down_revision = "0001_warehouse"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE core.patch_changes (
            change_id BIGSERIAL PRIMARY KEY,
            patch_id INT NOT NULL REFERENCES core.patches,
            hero_id INT NOT NULL REFERENCES core.heroes,
            change_type TEXT NOT NULL CHECK
                (change_type IN ('buff', 'nerf', 'adjust', 'revamp', 'new')),
            raw_text TEXT NOT NULL,
            snapshot_id BIGINT NOT NULL REFERENCES raw.snapshots,
            UNIQUE (patch_id, hero_id, change_type, raw_text)
        )
    """)
    op.execute("""
        CREATE TABLE core.hero_features (
            hero_id INT PRIMARY KEY REFERENCES core.heroes,
            offense SMALLINT CHECK (offense BETWEEN 0 AND 10),
            durability SMALLINT CHECK (durability BETWEEN 0 AND 10),
            control SMALLINT CHECK (control BETWEEN 0 AND 10),
            difficulty SMALLINT CHECK (difficulty BETWEEN 0 AND 10),
            specialties TEXT[] NOT NULL
        )
    """)


def downgrade():
    op.execute("DROP TABLE core.hero_features")
    op.execute("DROP TABLE core.patch_changes")
