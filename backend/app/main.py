import os
import io
import time
from uuid import uuid4
from threading import Lock, Thread
from typing import Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel, Field

from pypdf import PdfReader, PdfWriter

from .services.zpl_to_pdf import ConversionError, convert_zpl_to_pdf_bytes


class ConvertRequest(BaseModel):
    zpl: str = Field(min_length=1, description="Conteúdo ZPL")
    # Opções simples (podem ser usadas futuramente por um conversor real)
    dpi: Optional[int] = Field(default=600, ge=50, le=600)
    # DPI para o qual o ZPL foi "desenhado" (normalmente 203). Usado para manter tamanho físico ao renderizar em DPI maior.
    source_dpi: Optional[int] = Field(default=203, ge=50, le=600)
    # Preferência: centímetros (UX)
    width_cm: Optional[float] = Field(default=10.16, gt=0)
    height_cm: Optional[float] = Field(default=15.24, gt=0)
    # Compatibilidade (caso algum cliente antigo envie em polegadas)
    width_in: Optional[float] = Field(default=None, gt=0)
    height_in: Optional[float] = Field(default=None, gt=0)


class ConvertBatchRequest(BaseModel):
    zpls: list[str] = Field(min_length=1, description="Lista de ZPLs (1 ZPL = 1 página no PDF final)")
    dpi: Optional[int] = Field(default=600, ge=50, le=600)
    source_dpi: Optional[int] = Field(default=203, ge=50, le=600)
    width_cm: Optional[float] = Field(default=10.16, gt=0)
    height_cm: Optional[float] = Field(default=15.24, gt=0)
    width_in: Optional[float] = Field(default=None, gt=0)
    height_in: Optional[float] = Field(default=None, gt=0)


def _parse_cors_origins(value: str) -> list[str]:
    items = [v.strip() for v in value.split(",")]
    return [v for v in items if v]


app = FastAPI(title="ZPL Converter API", version="0.1.0")


class _JobStatus(BaseModel):
    id: str
    status: str  # queued | running | done | error
    total: int
    done: int
    error: Optional[str] = None


class _JobRecord:
    def __init__(self, *, job_id: str, total: int) -> None:
        self.id = job_id
        self.status = "queued"
        self.total = total
        self.done = 0
        self.error: Optional[str] = None
        self.pdf_bytes: Optional[bytes] = None
        self.created_at = time.time()


_JOBS: dict[str, _JobRecord] = {}
_JOBS_LOCK = Lock()


def _jobs_cleanup(ttl_seconds: int = 15 * 60) -> None:
    now = time.time()
    with _JOBS_LOCK:
        stale = [job_id for job_id, job in _JOBS.items() if now - job.created_at > ttl_seconds]
        for job_id in stale:
            _JOBS.pop(job_id, None)


class ConvertBatchStartResponse(BaseModel):
    job_id: str
    total: int

cors_origins = _parse_cors_origins(os.getenv("CORS_ORIGINS", ""))
# Defaults úteis para dev (muita gente alterna entre localhost e 127.0.0.1)
default_dev_origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]
for origin in default_dev_origins:
    if origin not in cors_origins:
        cors_origins.append(origin)
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"] ,
    allow_headers=["*"] ,
)


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.post("/convert/zpl-to-pdf")
def convert_zpl_to_pdf(payload: ConvertRequest) -> Response:
    try:
        if payload.width_in and payload.height_in:
            width_in = payload.width_in
            height_in = payload.height_in
        else:
            width_in = (payload.width_cm or 10.16) / 2.54
            height_in = (payload.height_cm or 15.24) / 2.54

        pdf_bytes = convert_zpl_to_pdf_bytes(
            payload.zpl,
            dpi=payload.dpi or 203,
            source_dpi=payload.source_dpi or 203,
            width_in=width_in,
            height_in=height_in,
        )
    except NotImplementedError as e:
        raise HTTPException(status_code=501, detail=str(e))
    except ConversionError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)

    return Response(content=pdf_bytes, media_type="application/pdf")


@app.post("/convert/zpl-to-pdf-multipage")
def convert_zpl_batch_to_multipage_pdf(payload: ConvertBatchRequest) -> Response:
    try:
        if payload.width_in and payload.height_in:
            width_in = payload.width_in
            height_in = payload.height_in
        else:
            width_in = (payload.width_cm or 10.16) / 2.54
            height_in = (payload.height_cm or 15.24) / 2.54

        writer = PdfWriter()
        for zpl in payload.zpls:
            if not zpl or not zpl.strip():
                continue
            pdf_bytes = convert_zpl_to_pdf_bytes(
                zpl,
                dpi=payload.dpi or 203,
                source_dpi=payload.source_dpi or 203,
                width_in=width_in,
                height_in=height_in,
            )
            reader = PdfReader(io.BytesIO(pdf_bytes))
            for page in reader.pages:
                writer.add_page(page)

        if len(writer.pages) == 0:
            raise HTTPException(status_code=400, detail="Nenhum ZPL válido foi enviado.")

        out = io.BytesIO()
        writer.write(out)
        return Response(content=out.getvalue(), media_type="application/pdf")
    except NotImplementedError as e:
        raise HTTPException(status_code=501, detail=str(e))
    except ConversionError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


def _run_batch_job(job: _JobRecord, payload: ConvertBatchRequest) -> None:
    try:
        with _JOBS_LOCK:
            job.status = "running"

        if payload.width_in and payload.height_in:
            width_in = payload.width_in
            height_in = payload.height_in
        else:
            width_in = (payload.width_cm or 10.16) / 2.54
            height_in = (payload.height_cm or 15.24) / 2.54

        worker_count = int(os.getenv("BATCH_MAX_WORKERS", "4"))
        worker_count = max(1, min(12, worker_count))

        results: list[bytes | None] = [None] * len(payload.zpls)

        def _convert_one(index: int, zpl: str) -> tuple[int, bytes | None]:
            if not zpl or not zpl.strip():
                return index, None
            pdf_bytes = convert_zpl_to_pdf_bytes(
                zpl,
                dpi=payload.dpi or 203,
                source_dpi=payload.source_dpi or 203,
                width_in=width_in,
                height_in=height_in,
            )
            return index, pdf_bytes

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            future_map = {
                executor.submit(_convert_one, i, zpl): i for i, zpl in enumerate(payload.zpls)
            }

            for fut in as_completed(future_map):
                idx = future_map[fut]
                try:
                    i, pdf = fut.result()
                    results[i] = pdf
                    with _JOBS_LOCK:
                        job.done += 1
                except ConversionError as e:
                    with _JOBS_LOCK:
                        job.status = "error"
                        job.error = e.message
                    executor.shutdown(cancel_futures=True)
                    return
                except Exception as e:
                    with _JOBS_LOCK:
                        job.status = "error"
                        job.error = str(e)
                    executor.shutdown(cancel_futures=True)
                    return

        writer = PdfWriter()
        for pdf_bytes in results:
            if not pdf_bytes:
                continue
            reader = PdfReader(io.BytesIO(pdf_bytes))
            for page in reader.pages:
                writer.add_page(page)

        if len(writer.pages) == 0:
            with _JOBS_LOCK:
                job.status = "error"
                job.error = "Nenhum ZPL válido foi enviado."
            return

        out = io.BytesIO()
        writer.write(out)
        with _JOBS_LOCK:
            job.pdf_bytes = out.getvalue()
            job.status = "done"
    except ConversionError as e:
        with _JOBS_LOCK:
            job.status = "error"
            job.error = e.message
    except Exception as e:
        with _JOBS_LOCK:
            job.status = "error"
            job.error = str(e)


@app.post("/convert/zpl-to-pdf-multipage/async", response_model=ConvertBatchStartResponse)
def start_convert_zpl_batch(payload: ConvertBatchRequest) -> ConvertBatchStartResponse:
    _jobs_cleanup()

    total = len(payload.zpls)
    if total <= 0:
        raise HTTPException(status_code=400, detail="Nenhum ZPL foi enviado.")

    job_id = str(uuid4())
    job = _JobRecord(job_id=job_id, total=total)
    with _JOBS_LOCK:
        _JOBS[job_id] = job

    Thread(target=_run_batch_job, args=(job, payload), daemon=True).start()
    return ConvertBatchStartResponse(job_id=job_id, total=total)


@app.get("/convert/jobs/{job_id}", response_model=_JobStatus)
def get_job_status(job_id: str) -> _JobStatus:
    _jobs_cleanup()
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job não encontrado.")
        return _JobStatus(id=job.id, status=job.status, total=job.total, done=job.done, error=job.error)


@app.get("/convert/jobs/{job_id}/pdf")
def download_job_pdf(job_id: str) -> Response:
    _jobs_cleanup()
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job não encontrado.")
        if job.status == "error":
            raise HTTPException(status_code=502, detail=job.error or "Falha na conversão.")
        if job.status != "done" or not job.pdf_bytes:
            raise HTTPException(status_code=202, detail="Job ainda em processamento.")
        return Response(content=job.pdf_bytes, media_type="application/pdf")
