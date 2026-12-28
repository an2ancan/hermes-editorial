import sqlite3
conn = sqlite3.connect('/opt/hermes/data/editorial.db')
cur = conn.cursor()

# Check RU link msg_id 123
cur.execute('SELECT id, title, telegram_published, telegram_message_id, telegram_post_url FROM editorial_items WHERE telegram_message_id = 123')
rows = cur.fetchall()
print('RU msg_id=123 rows:')
for r in rows:
    print('  id=', r[0], '| pub=', r[2], '| msg=', r[3], '| url=', r[4])
    print('  title=', r[1][:80])

# Also verify no sa2r_eng links in EN file by searching the raw content
conn.close()