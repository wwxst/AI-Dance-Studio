@echo off
if not exist .venv python -m venv .venv
call .venv\Scripts\activate.bat
pip install -r requirements.txt
if not exist .env copy .env.example .env
echo Edit .env and add your Sub2API URL and API key. Press any key to start the server.
pause
uvicorn app.main:app --host 127.0.0.1 --port 8000
