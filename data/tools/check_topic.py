import sqlite3
conn = sqlite3.connect('/opt/hermes/data/editorial.db')
cur = conn.cursor()

url = 'https://phys.org/news/2026-11-space-centers-solar-panels-nuclear.html'
# Find source value in item_sources
cur.execute('SELECT * FROM item_sources WHERE source_value LIKE ?', ('%' + url[:30] + '%',))
rows = cur.fetchall()
print('item_sources match:', len(rows) > 0)
for row in rows:
    print('  id=', row[0], 'source=', row[1])

# Find editorial_items entry
cur.execute('SELECT id, title, telegram_published, telegram_message_id, telegram_post_url FROM editorial_items WHERE id = ?', (url,))
row = cur.fetchone()
print('editorial_items match:', row)

if row:
    pub_r = row[2]
    msg_r = row[3]
    post_r = row[4]
    print(f'  telegram_published={pub_r}, telegram_message_id={msg_r}')
    if pub_r == 1 and (msg_r is not None):
        # Need to check EN too - but this table might have separate columns
        pass

conn.close()