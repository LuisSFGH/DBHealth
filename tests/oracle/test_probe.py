
import time
from oracle_helpers import execute
def test_probe(admin, app):
    for n in ("burst", "steady"):
        execute(app, f"create table t_{n} (a number, b varchar2(100))")
        execute(app, f"insert into t_{n} select level, rpad('x',100) from dual connect by level<=20000")
        execute(app, f"create index i_{n} on t_{n}(a)")
    def use(n, times):
        for i in range(times): execute(app, f"select /*+ index(t i_{n}) */ b from t_{n} t where a = :a", {"a": i+1})
    t0=time.monotonic(); use("burst", 300); print("PROBE burst took", round(time.monotonic()-t0,2), flush=True)
    last=None
    while time.monotonic()-t0 < 1140:
        use("steady", 20)
        info=execute(admin,"select index_stats_enabled,index_stats_collection_type,active_elem_count,alloc_elem_count,flush_count,total_flush_duration,to_char(last_flush_time,'HH24:MI:SS') from v$index_usage_info")
        seen=execute(admin,"select name,total_access_count,to_char(last_used,'HH24:MI:SS') from dba_index_usage where owner='APP' order by 1")
        if (info,seen)!=last: print("PROBE", round(time.monotonic()-t0), info, seen, flush=True)
        last=(info,seen); time.sleep(5)
