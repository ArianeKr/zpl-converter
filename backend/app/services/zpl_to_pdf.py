import hashlib
import io
import os
import re
import time
from dataclasses import dataclass
from threading import Lock, local

import httpx


@dataclass(frozen=True)
class ConversionError(Exception):
    status_code: int
    message: str


_HTTPX_LOCAL = local()


def _get_thread_httpx_client(timeout_s: float) -> httpx.Client:
    client: httpx.Client | None = getattr(_HTTPX_LOCAL, "client", None)
    configured_timeout: float | None = getattr(_HTTPX_LOCAL, "timeout_s", None)

    if client is not None and configured_timeout == timeout_s:
        return client

    # HTTP/2 ajuda bastante em muitas requisições, mas depende do pacote extra `h2`.
    # Se não estiver instalado, cai para HTTP/1.1 (keep-alive ainda traz ganho).
    try:
        import h2  # noqa: F401

        http2_enabled = True
    except Exception:
        http2_enabled = False

    limits = httpx.Limits(max_keepalive_connections=20, max_connections=20)
    client = httpx.Client(timeout=timeout_s, limits=limits, http2=http2_enabled)
    _HTTPX_LOCAL.client = client
    _HTTPX_LOCAL.timeout_s = timeout_s
    return client


def _dpi_to_dpmm(dpi: int) -> int:
    # Labelary usa dpmm no caminho da URL.
    # Valores típicos: 6dpmm (152dpi), 8dpmm (203dpi), 12dpmm (300dpi), 24dpmm (600dpi).
    dpi = int(dpi)

    exact = {
        152: 6,
        203: 8,
        300: 12,
        600: 24,
    }
    if dpi in exact:
        return exact[dpi]

    # Fallback por faixa (mantém comportamento para valores fora do padrão)
    if dpi < 180:
        return 6
    if dpi < 260:
        return 8
    if dpi < 450:
        return 12
    return 24


def convert_zpl_to_pdf_bytes(
    zpl: str,
    dpi: int = 203,
    source_dpi: int = 203,
    width_in: float = 4.0,
    height_in: float = 6.0,
) -> bytes:
    base_url = os.getenv("LABELARY_BASE_URL", "https://api.labelary.com").rstrip("/")
    dpmm = _dpi_to_dpmm(dpi)

    if source_dpi and int(source_dpi) > 0 and int(source_dpi) != int(dpi):
        scale = float(dpi) / float(source_dpi)
        zpl = _scale_zpl(zpl, scale)

    # Endpoint: /v1/printers/{dpmm}dpmm/labels/{width}x{height}/{index}/
    # Ex.: https://api.labelary.com/v1/printers/8dpmm/labels/4x6/0/
    url = f"{base_url}/v1/printers/{dpmm}dpmm/labels/{width_in}x{height_in}/0/"

    # Se o ZPL for essencialmente um bitmap (GRF/GFA), aumentar DPI não cria detalhes novos.
    # Mas podemos melhorar a legibilidade aplicando um pós-processamento (contraste/sharp + engrossar traços)
    # sem precisar alterar o gerador do ZPL.
    bitmap_enhance_enabled = os.getenv("BITMAP_ENHANCE", "true").strip().lower() in {"1", "true", "yes", "on"}
    is_bitmap_zpl = _looks_like_bitmap_label(zpl)
    use_png_postprocess = bool(bitmap_enhance_enabled and is_bitmap_zpl and int(dpi) > 0 and int(source_dpi) > 0 and int(dpi) >= int(source_dpi))

    headers = {
        "Accept": "image/png" if use_png_postprocess else "application/pdf",
        "Content-Type": "application/x-www-form-urlencoded",
    }

    # Cache simples em memória para reduzir chamadas repetidas.
    cache_ttl = int(os.getenv("LABELARY_CACHE_TTL_SECONDS", "120"))
    cache_key = _make_cache_key(
        zpl=zpl,
        dpi=dpi,
        source_dpi=source_dpi,
        width_in=width_in,
        height_in=height_in,
        postprocess=("png_enhance" if use_png_postprocess else "none"),
    )
    cached = _cache_get(cache_key, cache_ttl)
    if cached is not None:
        return cached

    max_attempts = int(os.getenv("LABELARY_MAX_RETRIES", "3"))
    timeout_s = float(os.getenv("LABELARY_TIMEOUT_SECONDS", "60"))

    client = _get_thread_httpx_client(timeout_s)
    for attempt in range(1, max_attempts + 1):
        resp = client.post(url, content=zpl.encode("utf-8"), headers=headers)


        if resp.status_code == 200:
            out_bytes = resp.content
            if use_png_postprocess:
                try:
                    out_bytes = _enhanced_png_to_pdf_bytes(out_bytes, dpi=dpi)
                except Exception:
                    # Se o pós-processamento falhar por algum motivo, volta ao comportamento padrão:
                    # tenta ao menos retornar PDF (mesmo que menos legível).
                    # Para isso, faz uma nova requisição pedindo PDF.
                    pdf_headers = {**headers, "Accept": "application/pdf"}
                    pdf_resp = client.post(url, content=zpl.encode("utf-8"), headers=pdf_headers)
                    if pdf_resp.status_code == 200:
                        out_bytes = pdf_resp.content
                    else:
                        out_bytes = resp.content

            _cache_set(cache_key, out_bytes)
            return out_bytes

        if resp.status_code == 429:
            retry_after = _parse_retry_after_seconds(resp.headers.get("Retry-After"))
            wait_s = retry_after if retry_after is not None else min(2 ** attempt, 8)
            if attempt < max_attempts:
                time.sleep(wait_s)
                continue
            raise ConversionError(
                status_code=429,
                message=f"Limite de requisições do serviço excedido. Aguarde {wait_s}s e tente novamente.",
            )

        detail = resp.text.strip() if resp.text else ""
        raise ConversionError(
            status_code=502,
            message=f"Falha ao converter via Labelary (HTTP {resp.status_code}). {detail}".strip(),
        )

    raise ConversionError(status_code=502, message="Falha ao converter via Labelary.")


def _scale_int(value: str, scale: float) -> str:
    try:
        n = int(value)
    except ValueError:
        return value
    return str(max(0, int(round(n * scale))))


def _scale_int_clamped(value: str, scale: float, min_value: int, max_value: int) -> str:
    try:
        n = int(value)
    except ValueError:
        return value
    scaled = int(round(n * scale))
    return str(min(max_value, max(min_value, scaled)))


def _looks_like_bitmap_label(zpl: str) -> bool:
    # Heurística: download/recall de gráficos.
    # ~DG (download GRF), ^XG (recall GRF), ^GFA/^GF (graphic field).
    zpl_u = zpl.upper()
    return ("~DG" in zpl_u) or ("^XG" in zpl_u) or ("^GFA" in zpl_u) or ("^GF" in zpl_u)


def _enhanced_png_to_pdf_bytes(png_bytes: bytes, *, dpi: int) -> bytes:
    # Import lazy para não quebrar quem não usa esse caminho.
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    # Kernel ímpar. Defaults: 3 (até 300dpi), 5 (600dpi) — ajustável por env.
    default_kernel = "5" if int(dpi) >= 600 else "3"
    thick_kernel = int(os.getenv("BITMAP_THICKEN_KERNEL", default_kernel))
    thick_kernel = max(1, min(9, thick_kernel if thick_kernel % 2 == 1 else thick_kernel + 1))
    contrast_factor = float(os.getenv("BITMAP_CONTRAST", "1.25"))
    sharp_percent = int(os.getenv("BITMAP_UNSHARP_PERCENT", "160"))
    sharp_radius = float(os.getenv("BITMAP_UNSHARP_RADIUS", "1.2"))
    sharp_threshold = int(os.getenv("BITMAP_UNSHARP_THRESHOLD", "2"))

    with Image.open(io.BytesIO(png_bytes)) as im:
        # Normaliza
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        elif im.mode == "L":
            im = im.convert("RGB")

        # Contraste e nitidez
        im = ImageOps.autocontrast(im)
        im = ImageEnhance.Contrast(im).enhance(contrast_factor)
        im = im.filter(
            ImageFilter.UnsharpMask(radius=sharp_radius, percent=sharp_percent, threshold=sharp_threshold)
        )

        # Engrossa traços escuros: inverte -> MaxFilter -> inverte
        gray = im.convert("L")
        inv = ImageOps.invert(gray)
        inv = inv.filter(ImageFilter.MaxFilter(thick_kernel))
        thick = ImageOps.invert(inv)

        out = thick.convert("RGB")
        buf = io.BytesIO()
        out.save(buf, format="PDF", resolution=float(dpi))
        return buf.getvalue()


def _scale_zpl(zpl: str, scale: float) -> str:
    # Escala conservadora: coordenadas, dimensões e fontes mais comuns.
    # Não mexe em ^FD (dados) porque o match é por comandos específicos.

    def sub(pattern: str, repl):
        return re.sub(pattern, repl, zpl, flags=re.IGNORECASE)

    # ^FOx,y / ^FTx,y / ^LHx,y
    zpl_scaled = zpl

    zpl_scaled = re.sub(
        r"\^(FO|FT|LH)(-?\d+),(-?\d+)",
        lambda m: f"^{m.group(1)}{_scale_int(m.group(2), scale)},{_scale_int(m.group(3), scale)}",
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    # ^GBw,h,t,(...)  => escala w/h/t e rounding (se presente)
    zpl_scaled = re.sub(
        r"\^GB(\d+),(\d+),(\d+)(?:,([A-Z]))?(?:,(\d+))?",
        lambda m: "^GB"
        + _scale_int(m.group(1), scale)
        + ","
        + _scale_int(m.group(2), scale)
        + ","
        + _scale_int(m.group(3), scale)
        + ("," + m.group(4) if m.group(4) else "")
        + ("," + _scale_int(m.group(5), scale) if m.group(5) else ""),
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    # ^A..,h,w  (w pode ser omitido)
    zpl_scaled = re.sub(
        r"\^A([A-Z0-9@])([A-Z]),(\d+)(?:,(\d+))?",
        lambda m: f"^A{m.group(1)}{m.group(2)},{_scale_int(m.group(3), scale)}"
        + ("," + _scale_int(m.group(4), scale) if m.group(4) is not None else ""),
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    # ^CFfont,h,w (w pode ser omitido)
    zpl_scaled = re.sub(
        r"\^CF([^,\^]+),(\d+)(?:,(\d+))?",
        lambda m: f"^CF{m.group(1)},{_scale_int(m.group(2), scale)}"
        + ("," + _scale_int(m.group(3), scale) if m.group(3) is not None else ""),
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    # ^FBw,h,s,j (w e s são em dots)
    zpl_scaled = re.sub(
        r"\^FB(\d+),(\d+),(\d+),([A-Z0-9])",
        lambda m: f"^FB{_scale_int(m.group(1), scale)},{m.group(2)},{_scale_int(m.group(3), scale)},{m.group(4)}",
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    # ^BYw,r,h (r e h podem ser omitidos). Escala w e h, preserva ratio.
    zpl_scaled = re.sub(
        r"\^BY(\d+)(?:,(\d+(?:\.\d+)?))?(?:,(\d+))?",
        lambda m: "^BY"
        + _scale_int(m.group(1), scale)
        + ("," + m.group(2) if m.group(2) is not None else "")
        + ("," + _scale_int(m.group(3), scale) if m.group(3) is not None else ""),
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    # Barcodes comuns
    # ^BCo,h,... => escala altura (h)
    zpl_scaled = re.sub(
        r"\^BC([A-Z]),(\d+)([^\^]*)",
        lambda m: f"^BC{m.group(1)},{_scale_int(m.group(2), scale)}{m.group(3)}",
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    # ^BQN o,model,magnification  => escala magnification (1..10)
    zpl_scaled = re.sub(
        r"\^BQN([A-Z]),(\d+),(\d+)",
        lambda m: f"^BQN{m.group(1)},{m.group(2)},{_scale_int_clamped(m.group(3), scale, 1, 10)}",
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    # ^BQ o,model,magnification  => escala magnification (1..10)
    zpl_scaled = re.sub(
        r"\^BQ([A-Z]),(\d+),(\d+)",
        lambda m: f"^BQ{m.group(1)},{m.group(2)},{_scale_int_clamped(m.group(3), scale, 1, 10)}",
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    # ^BX o,h,s,c,r,f,g => escala h (altura do símbolo)
    zpl_scaled = re.sub(
        r"\^BX([A-Z]),(\d+)([^\^]*)",
        lambda m: f"^BX{m.group(1)},{_scale_int(m.group(2), scale)}{m.group(3)}",
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    # ^PW / ^LL (largura/comprimento em dots)
    zpl_scaled = re.sub(
        r"\^(PW|LL)(\d+)",
        lambda m: f"^{m.group(1)}{_scale_int(m.group(2), scale)}",
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    # ^XGd:o.x,t,m  => recorda gráfico (.GRF/.PNG). Os fatores x,y (1..10) são multiplicadores.
    # Ex.: ^XGR:DEMO.GRF,1,1
    zpl_scaled = re.sub(
        r"\^XG([^,\^]+),(\d+),(\d+)",
        lambda m: f"^XG{m.group(1)},{_scale_int_clamped(m.group(2), scale, 1, 10)},{_scale_int_clamped(m.group(3), scale, 1, 10)}",
        zpl_scaled,
        flags=re.IGNORECASE,
    )

    return zpl_scaled


_PDF_CACHE: dict[str, tuple[float, bytes]] = {}
_PDF_CACHE_LOCK = Lock()


def _make_cache_key(
    *, zpl: str, dpi: int, source_dpi: int, width_in: float, height_in: float, postprocess: str = "none"
) -> str:
    h = hashlib.sha256()
    h.update(zpl.encode("utf-8"))
    # `postprocess` altera a saída mesmo com o mesmo ZPL.
    h.update(f"|dpi={dpi}|source_dpi={source_dpi}|w={width_in}|h={height_in}|pp={postprocess}".encode("utf-8"))
    return h.hexdigest()


def _cache_get(key: str, ttl_seconds: int) -> bytes | None:
    if ttl_seconds <= 0:
        return None
    now = time.time()
    with _PDF_CACHE_LOCK:
        item = _PDF_CACHE.get(key)
        if not item:
            return None
        ts, data = item
        if now - ts > ttl_seconds:
            _PDF_CACHE.pop(key, None)
            return None
        return data


def _cache_set(key: str, data: bytes) -> None:
    with _PDF_CACHE_LOCK:
        _PDF_CACHE[key] = (time.time(), data)


def _parse_retry_after_seconds(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None
