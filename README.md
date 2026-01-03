# ZPL Converter (ZPL → PDF)

Monorepo com:
- `frontend/`: Next.js (UI web)
- `backend/`: Python + FastAPI (API de conversão)

## Estrutura
- `assets/`: exemplos e arquivos de apoio
- `frontend/`: app web
- `backend/`: API

## Como rodar (dev)

## Pré-requisitos
- Node.js (recomendado 18+), para rodar o frontend (`npm`, `npx`).
- Python 3.11+ (ou 3.10+), para rodar o backend.

### Backend
1. Entre em `backend/`
2. Crie/ative um venv
3. Instale deps: `pip install -r requirements.txt`
4. Rode: `uvicorn app.main:app --reload --host 0.0.0.0 --port 8000`

### Frontend
> Requer Node.js instalado (para ter `npm`/`npx`).

1. Entre em `frontend/`
2. Instale deps: `npm install`
3. Rode: `npm run dev`

## Notas
- A rota principal é `POST /convert/zpl-to-pdf`.
- A implementação de conversão está inicialmente em modo "stub" (retorna 501). Você pode plugar:
  - conversão local via libs compatíveis, ou
  - um serviço externo (ex.: Labelary) no backend.
