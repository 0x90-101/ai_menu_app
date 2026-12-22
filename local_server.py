"""Local test server, including admin UI and initial account setup."""
import secrets
from pathlib import Path
from getpass import getpass
import webbrowser
from threading import Timer

import uvicorn
from fastapi.responses import FileResponse

def setup_env():
    path = Path('.env')
    if not path.exists():
        template = Path('env.example').read_text(encoding='utf8')
        path.write_text(template.replace('SECRET_KEY=', 'SECRET_KEY='+secrets.token_urlsafe(48)), encoding='utf8')

if __name__ == '__main__':
    setup_env()
    if not Path("restaurant.db").exists() and Path("demo.sql").exists():
        import sqlite3
        with sqlite3.connect("restaurant.db") as conn:
            conn.executescript(Path("demo.sql").read_text(encoding="utf8"))

from main import app
from database import db

@app.get('/', include_in_schema=False)
@app.get('/admin', include_in_schema=False)
def admin_page():
    return FileResponse('admin.html')

if __name__ == '__main__':
    if not db.get_all_admin_users():
        while True:
            password = getpass('Create password for admin (8+ characters, hidden): ')
            if len(password)>=8 and password==getpass('Repeat password: '):
                break
            print('Too short or passwords differ.')
        db.create_admin_user(dict(login='admin', password=password, role='superuser'))
    print('Admin: http://127.0.0.1:8000/admin   API: http://127.0.0.1:8000/docs')
    Timer(2, webbrowser.open, args=['http://127.0.0.1:8000/admin']).start()
    uvicorn.run(app, host='127.0.0.1', port=8000)
