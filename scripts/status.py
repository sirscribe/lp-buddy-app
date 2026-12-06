import sqlite3

conn = sqlite3.connect("file:data/lp.sqlite?mode=ro", uri=True)
print("status")
for row in conn.execute("SELECT status, COUNT(*) FROM episodes GROUP BY status"):
    print(row)
print("sources")
for row in conn.execute(
    "SELECT IFNULL(transcript_source,'(none)'), COUNT(*) FROM episodes GROUP BY 1"
):
    print(row)
print("latest local")
for row in conn.execute(
    """
    SELECT substr(e.title,1,60), e.preacher,
           (SELECT speaker FROM segments s WHERE s.episode_id = e.id ORDER BY start_sec LIMIT 1),
           (SELECT COUNT(*) FROM segments s WHERE s.episode_id = e.id)
    FROM episodes e
    WHERE e.transcript_source = 'local'
    ORDER BY e.updated_at DESC
    LIMIT 4
    """
):
    print(row)
