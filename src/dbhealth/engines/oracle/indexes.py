"""Indexes without recorded use, as candidates to look into."""

from dbhealth.core.checks import CheckSkipped
from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import MB, format_size
from dbhealth.engines.oracle.rows import fetch

VIEWS = (
    "sys.v_$index_usage_info", "sys.dba_index_usage", "sys.dba_indexes", "sys.dba_segments",
    "sys.dba_objects", "sys.dba_users", "sys.dba_constraints", "sys.dba_cons_columns",
    "sys.dba_ind_columns",
)

TRACKING = """
select index_stats_enabled as enabled, index_stats_collection_type as sampled
from sys.v_$index_usage_info
"""

# Never listed, because they do more than speed up queries: unique indexes, those
# behind a primary key or unique constraint, and those whose first columns are the
# columns of a foreign key, in any order. Without such an index, a change to the
# parent table can lock the child table.
UNUSED_INDEXES = """
with candidates as (
  select /*+ materialize */ i.owner, i.index_name, i.table_owner, i.table_name,
         s.size_bytes, sysdate - o.created as days
  from sys.dba_indexes i
  join sys.dba_users u on u.username = i.owner and u.oracle_maintained = 'N'
  join sys.dba_objects o on o.owner = i.owner and o.object_name = i.index_name
                        and o.object_type = 'INDEX'
  join (select owner, segment_name, sum(bytes) as size_bytes
        from sys.dba_segments
        where segment_type like 'INDEX%'
        group by owner, segment_name) s
    on s.owner = i.owner and s.segment_name = i.index_name
  left join sys.dba_index_usage iu on iu.object_id = o.object_id
  where i.uniqueness = 'NONUNIQUE'
    and (i.index_type in ('NORMAL', 'NORMAL/REV', 'BITMAP')
         or i.index_type like 'FUNCTION-BASED%')
    and nvl(iu.total_access_count, 0) = 0
    and s.size_bytes > :min_bytes
)
select c.owner || '.' || c.index_name as name,
       c.table_owner || '.' || c.table_name as table_name, c.size_bytes, c.days
from candidates c
where not exists (
  select 1 from sys.dba_constraints k
  where k.constraint_type in ('P', 'U')
    and k.index_name = c.index_name and nvl(k.index_owner, k.owner) = c.owner
)
and not exists (
  select 1 from sys.dba_constraints f
  where f.constraint_type = 'R' and f.owner = c.table_owner and f.table_name = c.table_name
    and (select count(*) from sys.dba_cons_columns fc
         where fc.owner = f.owner and fc.constraint_name = f.constraint_name)
      = (select count(*) from sys.dba_cons_columns fc
         join sys.dba_ind_columns ic
           on ic.index_owner = c.owner and ic.index_name = c.index_name
          and ic.column_name = fc.column_name
         where fc.owner = f.owner and fc.constraint_name = f.constraint_name
           and ic.column_position <= (
             select count(*) from sys.dba_cons_columns n
             where n.owner = f.owner and n.constraint_name = f.constraint_name))
)
order by c.size_bytes desc, name
"""


def check(conn, thresholds: Thresholds) -> list[Finding]:
    tracking = fetch(conn, TRACKING)
    if not tracking or not tracking[0]["enabled"]:
        raise CheckSkipped("this database does not record index usage",
                           "Leave the check out with --skip indexes.")
    rows = fetch(conn, UNUSED_INDEXES, {"min_bytes": thresholds.index_min_mb * MB})
    return evaluate(rows, sampled=bool(tracking[0]["sampled"]), thresholds=thresholds)


def evaluate(rows: list[dict], *, sampled: bool, thresholds: Thresholds) -> list[Finding]:
    return [_finding(row, sampled, thresholds) for row in rows]


def _finding(row: dict, sampled: bool, thresholds: Thresholds) -> Finding:
    wanted = thresholds.index_min_stats_days
    early = row["days"] < wanted
    next_step = "Do not drop based on this report. "
    if early:
        next_step += f"Wait until the index has existed for {wanted} days. "
    if sampled:
        next_step += "Usage is sampled here, so rare use can be missed. "
    next_step += (
        "To test, make it invisible first (ALTER INDEX ... INVISIBLE), which can be undone at once."
    )
    return Finding(
        engine="oracle",
        check="indexes",
        severity=Severity.INFO,
        object=row["name"],
        message=(
            f"{row['name']}: unused index candidate (no recorded use; created "
            f"{int(row['days'])} days ago{', too early to judge' if early else ''}), "
            f"{format_size(row['size_bytes'])}"
        ),
        values={
            "table": row["table_name"],
            "size_bytes": row["size_bytes"],
            "index_age_days": row["days"],
            "minimum_observation_days": wanted,
            "usage_sampled": sampled,
        },
        next_step=next_step,
    )
