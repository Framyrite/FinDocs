from contextlib import contextmanager

from sqlalchemy import text

from app.domain.recovery import Pause, Snapshot


class PauseMixin:
    def pause_gc(self, owner, ttl_s):
        if ttl_s <= 0 or ttl_s > 21600:
            raise ValueError("invalid pause TTL")
        with self.engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(1178870867, 1)"))
            row = conn.execute(
                text("""
                INSERT INTO findocs.maintenance_flags (name, until, set_by, owner, fence)
                VALUES ('gc_paused', clock_timestamp() + (:ttl * interval '1 second'),
                        CAST(:owner AS text), :owner, nextval('findocs.gc_pause_fence_seq'))
                ON CONFLICT (name) DO UPDATE SET until = EXCLUDED.until,
                    set_by = EXCLUDED.set_by, owner = EXCLUDED.owner, fence = EXCLUDED.fence
                WHERE findocs.maintenance_flags.until <= clock_timestamp()
                RETURNING owner, fence, until
            """),
                {"owner": owner, "ttl": ttl_s},
            ).one_or_none()
            if row is None:
                raise RuntimeError("GC is already paused")
            return Pause(row.owner, row.fence, row.until)

    def renew(self, pause, ttl_s):
        if ttl_s <= 0 or ttl_s > 21600:
            raise ValueError("invalid pause TTL")
        with self.engine.begin() as conn:
            row = conn.execute(
                text("""
                UPDATE findocs.maintenance_flags
                SET until = clock_timestamp() + (:ttl * interval '1 second')
                WHERE name = 'gc_paused' AND owner = :owner AND fence = :fence
                  AND until > clock_timestamp()
                RETURNING owner, fence, until
            """),
                {"ttl": ttl_s, "owner": pause.owner, "fence": pause.fence},
            ).one_or_none()
            if row is None:
                raise RuntimeError("GC pause lease lost")
            return Pause(row.owner, row.fence, row.until)

    def release(self, pause):
        with self.engine.begin() as conn:
            result = conn.execute(
                text("""
                DELETE FROM findocs.maintenance_flags
                WHERE name = 'gc_paused' AND owner = :owner AND fence = :fence
                  AND until > clock_timestamp()
            """),
                {"owner": pause.owner, "fence": pause.fence},
            )
            return result.rowcount == 1

    @contextmanager
    def hold_snapshot(self, pause):
        with self.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:  # noqa: SIM117
            with conn.begin():
                conn.execute(text("SET TRANSACTION READ ONLY"))
                row = conn.execute(
                    text("""
                    SELECT pg_export_snapshot() AS exported_id,
                           pg_current_snapshot()::text AS db_snapshot,
                           clock_timestamp() AS db_snapshot_at
                    WHERE EXISTS (SELECT 1 FROM findocs.maintenance_flags
                        WHERE name = 'gc_paused' AND owner = :owner AND fence = :fence
                          AND until > clock_timestamp())
                """),
                    {"owner": pause.owner, "fence": pause.fence},
                ).one_or_none()
                if row is None:
                    raise RuntimeError("GC pause lease lost")
                yield Snapshot(row.exported_id, row.db_snapshot, row.db_snapshot_at)
                with self.engine.connect() as check_conn:
                    valid = check_conn.execute(
                        text("""
                        SELECT EXISTS (SELECT 1 FROM findocs.maintenance_flags
                            WHERE name = 'gc_paused' AND owner = :owner AND fence = :fence
                              AND until > clock_timestamp())
                    """),
                        {"owner": pause.owner, "fence": pause.fence},
                    ).scalar_one()
                    if not valid:
                        raise RuntimeError("GC pause lease lost")
