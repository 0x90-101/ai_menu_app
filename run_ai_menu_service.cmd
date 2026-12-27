@echo off
cd /d "D:\проект\ai_menu_app"
"C:\Users\alyab\AppData\Local\Programs\Python\Python310\python.exe" -m uvicorn main:app --host 127.0.0.1 --port 8000 >> "D:\проект\ai_menu_app\uvicorn-service.log" 2>&1
