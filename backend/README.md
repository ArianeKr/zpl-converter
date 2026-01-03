# Backend (FastAPI)

## Rodar

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

## Endpoints
- `GET /health`
- `POST /convert/zpl-to-pdf`

A conversão está em modo stub (501) até você plugar um conversor.
