"""Store patch-level hero estimates and their chart data."""

from alembic import op

revision = "0003_patch_impact"
down_revision = "0002_mvp"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE analytics.patch_effects (
            patch_id INT NOT NULL REFERENCES core.patches,
            hero_id INT NOT NULL REFERENCES core.heroes,
            rank_tier TEXT NOT NULL,
            window_days INT NOT NULL,
            metric TEXT NOT NULL CHECK (metric IN ('win_rate', 'pick_rate', 'ban_rate')),
            method TEXT NOT NULL CHECK (method IN ('its', 'did')),
            effect DOUBLE PRECISION NOT NULL,
            ci_low DOUBLE PRECISION NOT NULL,
            ci_high DOUBLE PRECISION NOT NULL,
            slope DOUBLE PRECISION,
            pre_days INT NOT NULL,
            post_days INT NOT NULL,
            n_controls INT NOT NULL,
            chart JSONB NOT NULL,
            model_version TEXT NOT NULL,
            PRIMARY KEY (patch_id, hero_id, rank_tier, window_days, metric, method)
        )
    """)


def downgrade():
    op.execute("DROP TABLE analytics.patch_effects")
