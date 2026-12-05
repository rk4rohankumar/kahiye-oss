"""pstn_v1: the sub-project 2 winning turn profile becomes the platform default

Revision ID: 0006
Revises: 0005
Create Date: 2026-10-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PSTN_V1 = {
    "name": "pstn_v1",
    "version": 1,
    "vad": {"analyzer": "silero", "confidence": 0.7, "start_secs": 0.4, "stop_secs": 0.2, "min_volume": 0.0},
    "stt": {"sarvam_endpointing": "vad", "stream_type": "fast", "silence_duration_ms": 400},
    "user_turn_strategies": {
        "start": [
            {"type": "min_words", "from": "barge_in", "use_interim": True},
            {"type": "vad_min_speech", "from": "barge_in"},
        ],
        "stop": [{"type": "external", "timeout_s": 0.2}],
    },
    "barge_in": {"enabled": True, "min_speech_s": 0.5, "min_words": 2, "non_interruptible": ["disclosure"]},
    "silence": {"probe_after_s": 8, "max_probes": 2, "idle_timeout_s": 60},
    "max_duration": {"wrap_up_before_end_s": 30},
    "outbound_opener": {"mode": "wait_for_user", "wait_s": 1.5},
}
TURN_PROFILES = sa.table(
    "turn_profiles",
    sa.column("name", sa.Text),
    sa.column("version", sa.Integer),
    sa.column("config", postgresql.JSONB),
    schema="app",
)
PLATFORM_SETTINGS = sa.table("platform_settings", sa.column("default_turn_profile", postgresql.JSONB), schema="app")


def upgrade() -> None:
    op.bulk_insert(TURN_PROFILES, [{"name": "pstn_v1", "version": 1, "config": PSTN_V1}])
    op.execute(PLATFORM_SETTINGS.update().values(default_turn_profile={"name": "pstn_v1", "version": 1}))


def downgrade() -> None:
    op.execute(PLATFORM_SETTINGS.update().values(default_turn_profile={"name": "pstn_c", "version": 1}))
    op.execute(TURN_PROFILES.delete().where(TURN_PROFILES.c.name == "pstn_v1", TURN_PROFILES.c.version == 1))
