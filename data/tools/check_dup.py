import sqlite3
conn = sqlite3.connect('/opt/hermes/data/editorial.db')
cur = conn.cursor()

# Check t_2da841f5 URL
url = 'https://phys.org/news/2026-11-mathematical-age-degradation-lunar-impact.html'
cur.execute('SELECT * FROM item_sources WHERE source_value = ?', (url,))
rows = cur.fetchall()
print('t_2da841f5 URL in item_sources:', len(rows) > 0)
for row in rows:
    print('Source:', row[0], 'value:', row[1])

# Also search by partial title match
cur.execute("SELECT id, title FROM editorial_items WHERE title LIKE '%lunar%' OR title LIKE '%Chang%' OR title LIKE '%crater%'")
rows2 = cur.fetchall()
print('Matching titles in DB:', len(rows2))
for r in rows2:
    print('  ID:', r[0], '|', r[1][:80])

conn.close()