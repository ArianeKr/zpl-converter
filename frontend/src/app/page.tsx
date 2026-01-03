"use client";

import { useEffect, useMemo, useState } from "react";
import {
  convertZplToPdf,
  convertZplsToMultipagePdf,
  downloadMultipageJobPdf,
  getMultipageJobStatus,
  startMultipageJob,
  type BatchJobStatus
} from "../lib/api";

const SAMPLE_ZPL = `^XA
^FO50,50^A0N,50,50^FDHello ZPL^FS
^FO50,120^BCN,80,Y,N,N
^FD1234567890^FS
^XZ
`;

function splitZplIntoLabels(input: string): string[] {
  const text = input || "";
  const pieces: Array<{ prefix: string; block: string }> = [];

  let pos = 0;
  while (true) {
    const xa = text.indexOf("^XA", pos);
    if (xa === -1) break;
    const prefix = text.slice(pos, xa);
    const xz = text.indexOf("^XZ", xa);
    if (xz === -1) {
      // Sem fechamento, pega o resto.
      pieces.push({ prefix, block: text.slice(xa) });
      pos = text.length;
      break;
    }
    pieces.push({ prefix, block: text.slice(xa, xz + 3) });
    pos = xz + 3;
  }

  if (pieces.length === 0) {
    const trimmed = text.trim();
    return trimmed ? [trimmed] : [];
  }

  const isPrintBlock = (block: string) => {
    const b = block.toUpperCase();
    return (
      b.includes("^FO") ||
      b.includes("^FD") ||
      b.includes("^FT") ||
      b.includes("^XG") ||
      b.includes("^GF") ||
      b.includes("^GFA") ||
      b.includes("^BC") ||
      b.includes("^BQN") ||
      b.includes("^BQ") ||
      b.includes("^BX") ||
      b.includes("^A") ||
      b.includes("^CF") ||
      b.includes("^GB") ||
      b.includes("^PW") ||
      b.includes("^LL")
    );
  };

  const isCleanupBlock = (block: string) => {
    const b = block.toUpperCase();
    // Ex.: ^XA^IDR:DEMO.GRF^FS^XZ
    return b.includes("^ID") && !isPrintBlock(block);
  };

  const labels: string[] = [];
  let current = "";
  let currentHasPrint = false;

  for (const piece of pieces) {
    const combined = `${piece.prefix}${piece.block}`.trim();
    if (!combined) continue;

    const print = isPrintBlock(piece.block);
    const cleanup = isCleanupBlock(piece.block);

    if (cleanup) {
      if (!current) {
        current = combined;
      } else {
        current = `${current}\n${combined}`;
      }
      continue;
    }

    // Bloco de impressão
    if (current && currentHasPrint) {
      labels.push(current.trim());
      current = combined;
      currentHasPrint = print;
    } else {
      current = current ? `${current}\n${combined}` : combined;
      currentHasPrint = currentHasPrint || print;
    }
  }

  if (current.trim()) labels.push(current.trim());
  return labels;
}

function looksLikeBitmapLabel(zpl: string): boolean {
  const u = (zpl || "").toUpperCase();
  return u.includes("~DG") || u.includes("^XG") || u.includes("^GFA") || u.includes("^GF");
}

function extractFirstFieldData(zpl: string): string | null {
  // Best-effort: pega o primeiro ^FD...^FS para dar um resumo humano.
  const m = (zpl || "").match(/\^FD([\s\S]*?)\^FS/i);
  if (!m) return null;
  const raw = (m[1] || "").trim();
  if (!raw) return null;
  const singleLine = raw.replace(/\s+/g, " ");
  return singleLine.length > 40 ? `${singleLine.slice(0, 40)}…` : singleLine;
}

export default function HomePage() {
  const [zpl, setZpl] = useState<string>(SAMPLE_ZPL);
  const [widthCm, setWidthCm] = useState<number>(10.16);
  const [heightCm, setHeightCm] = useState<number>(15.24);
  // Padrão fixo: saída em 600 DPI (mais nítido). Mantém source_dpi=203 para preservar tamanho físico do ZPL.
  const dpi = 600;
  const sourceDpi = 203;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [job, setJob] = useState<BatchJobStatus | null>(null);
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewName, setPreviewName] = useState<string | null>(null);
  const [previewBlob, setPreviewBlob] = useState<Blob | null>(null);
  const [lastPreviewInputs, setLastPreviewInputs] = useState<{
    zpl: string;
    widthCm: number;
    heightCm: number;
  } | null>(null);

  const detectedLabels = useMemo(() => splitZplIntoLabels(zpl), [zpl]);

  const labelInfos = useMemo(() => {
    return detectedLabels.map((label) => {
      const isBitmap = looksLikeBitmapLabel(label);
      const snippet = isBitmap ? null : extractFirstFieldData(label);
      return {
        isBitmap,
        kind: isBitmap ? "bitmap" : "texto",
        snippet,
        size: (label || "").length
      };
    });
  }, [detectedLabels]);

  useEffect(() => {
    if (selectedIndex < 0 || selectedIndex >= detectedLabels.length) {
      setSelectedIndex(0);
    }
  }, [detectedLabels.length, selectedIndex]);

  useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    };
  }, [previewUrl]);

  const sizeOk = useMemo(() => widthCm > 0 && heightCm > 0, [widthCm, heightCm]);
  const canRefresh = useMemo(() => zpl.trim().length > 0 && sizeOk && !busy, [zpl, sizeOk, busy]);

  const isPreviewStale = useMemo(() => {
    if (!previewBlob || !lastPreviewInputs) return true;
    return (
      lastPreviewInputs.zpl !== zpl ||
      lastPreviewInputs.widthCm !== widthCm ||
      lastPreviewInputs.heightCm !== heightCm
    );
  }, [previewBlob, lastPreviewInputs, zpl, widthCm, heightCm]);

  const previewState = useMemo<"none" | "loading" | "stale" | "ready">(() => {
    if (busy) return "loading";
    if (!previewUrl) return "none";
    return isPreviewStale ? "stale" : "ready";
  }, [busy, previewUrl, isPreviewStale]);

  const refreshButtonClass = useMemo(() => {
    // Se está atualizado e há preview, refresh vira ação secundária.
    return previewState === "ready" ? "button buttonSecondary" : "button";
  }, [previewState]);

  const downloadButtonClass = useMemo(() => {
    // Se ainda não está pronto, download fica secundário/desabilitado.
    return previewState === "ready" ? "button" : "button buttonSecondary";
  }, [previewState]);

  async function refreshPreview(): Promise<void> {
    setError(null);
    setBusy(true);
    setJob(null);

    try {
      const options = {
        width_cm: widthCm,
        height_cm: heightCm,
        source_dpi: sourceDpi,
        dpi
      };

      let pdfBlob: Blob;
      if (detectedLabels.length > 1) {
        try {
          const started = await startMultipageJob(detectedLabels, options);
          setJob({ id: started.job_id, status: "queued", total: started.total, done: 0 });

          const pollIntervalMs = 700;
          const maxWaitMs = 20 * 60 * 1000; // segurança
          const startedAt = Date.now();

          while (true) {
            if (Date.now() - startedAt > maxWaitMs) {
              throw new Error("Tempo limite aguardando a conversão terminar.");
            }

            const status = await getMultipageJobStatus(started.job_id);
            setJob(status);

            if (status.status === "done") {
              pdfBlob = await downloadMultipageJobPdf(started.job_id);
              break;
            }
            if (status.status === "error") {
              throw new Error(status.error || "Falha na conversão.");
            }

            await new Promise((r) => setTimeout(r, pollIntervalMs));
          }
        } catch (e) {
          const message = e instanceof Error ? e.message : String(e);
          // Se o backend ainda não tiver os endpoints async, faz fallback para o endpoint síncrono.
          if (message.includes("HTTP 404") || message.includes("Not Found")) {
            setJob(null);
            pdfBlob = await convertZplsToMultipagePdf(detectedLabels, options);
          } else {
            throw e;
          }
        }
      } else {
        pdfBlob = await convertZplToPdf(zpl, options);
      }
      const url = URL.createObjectURL(pdfBlob);
      const name = detectedLabels.length > 1 ? "labels.pdf" : "label.pdf";
      setPreviewName(name);
      setPreviewBlob(pdfBlob);
      setLastPreviewInputs({ zpl, widthCm, heightCm });
      setPreviewUrl((prev) => {
        if (prev) URL.revokeObjectURL(prev);
        return url;
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Erro inesperado");
    } finally {
      setBusy(false);
    }
  }

  async function onDownload() {
    setError(null);
    try {
      if (isPreviewStale) {
        await refreshPreview();
      }

      const url = previewUrl;
      const name = previewName || (detectedLabels.length > 1 ? "labels.pdf" : "label.pdf");
      if (!url) {
        throw new Error("Gere o preview antes de baixar.");
      }

      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Erro inesperado");
    }
  }

  return (
    <main className="page">
      <header className="header">
        <div>
          <h1 className="title">ZPL → PDF</h1>
          <p className="subtitle">Converta etiquetas ZPL para PDF em segundos.</p>
        </div>
      </header>

      <section className="card">
        <div className="grid">
          <div className="field">
            <div className="label">Largura (cm)</div>
            <input
              className="input"
              type="number"
              step="0.1"
              min="0.1"
              value={widthCm}
              onChange={(e) => setWidthCm(Number(e.target.value))}
            />
            <div className="help">Ex.: 10,16 para etiqueta 4x6.</div>
          </div>

          <div className="field">
            <div className="label">Altura (cm)</div>
            <input
              className="input"
              type="number"
              step="0.1"
              min="0.1"
              value={heightCm}
              onChange={(e) => setHeightCm(Number(e.target.value))}
            />
            <div className="help">Ex.: 15,24 para etiqueta 4x6.</div>
          </div>
          <div className="field">
            <div className="label">Resolução de saída</div>
            <input className="input" value="600 DPI" disabled />
            <div className="help">Padrão fixo para maior nitidez.</div>
          </div>
        </div>

        {!sizeOk ? (
          <div className="alert">Informe largura e altura maiores que 0.</div>
        ) : null}

        <div className="field" style={{ marginTop: 14 }}>
          <div className="label">ZPL</div>
          <textarea className="textarea" value={zpl} onChange={(e) => setZpl(e.target.value)} />
          <div className="help">
            Tamanho: {widthCm.toFixed(2)} x {heightCm.toFixed(2)} cm • Saída: 600 DPI
          </div>
          <div className="help">
            Detectadas {Math.max(detectedLabels.length, 0)} etiquetas • Saída em PDF multipágina.
          </div>
        </div>

        <div className="workspace" style={{ marginTop: 14 }}>
          <div className="panel">
            <div className="panelHeader">
              <div className="panelTitle">Etiquetas detectadas</div>
              <div className="panelMeta">{detectedLabels.length}</div>
            </div>

            {detectedLabels.length > 0 ? (
              <div className="fileList" role="list">
                {detectedLabels.map((_, i) => (
                  <button
                    key={i}
                    type="button"
                    className={i === selectedIndex ? "fileItem fileItemActive" : "fileItem"}
                    onClick={() => setSelectedIndex(i)}
                    title={labelInfos[i]?.snippet || `Etiqueta ${i + 1}`}
                  >
                    <div className="fileItemNum">{i + 1}</div>
                    <div className="fileItemBody">
                      <div className="fileItemTitle">Etiqueta {i + 1}</div>
                      <div className="fileItemText">
                        {labelInfos[i]?.kind}{labelInfos[i]?.snippet ? ` • ${labelInfos[i].snippet}` : ""} • {labelInfos[i]?.size} chars
                      </div>
                    </div>
                  </button>
                ))}
              </div>
            ) : (
              <div className="help">Cole um ZPL com ^XA...^XZ para listar as etiquetas.</div>
            )}

            <div className="field" style={{ marginTop: 12 }}>
              <div className="label">Etiqueta selecionada</div>
              <textarea
                className="textarea"
                style={{ minHeight: 160 }}
                value={detectedLabels[selectedIndex] || ""}
                readOnly
              />
              {detectedLabels.length > 0 ? (
                <div className="help">Etiqueta {selectedIndex + 1} de {detectedLabels.length}</div>
              ) : null}
            </div>

            <div className="actions" style={{ marginTop: 12 }}>
              <button className={refreshButtonClass} onClick={refreshPreview} disabled={!canRefresh}>
                {busy ? "Gerando…" : "Gerar preview"}
              </button>
            </div>

            {job && detectedLabels.length > 1 ? (
              <div className="help" style={{ width: "100%", marginTop: 10 }}>
                <div>
                  Progresso: {job.done}/{job.total}
                </div>
                <progress
                  style={{ width: "100%" }}
                  max={Math.max(job.total, 1)}
                  value={Math.min(job.done, job.total)}
                />
              </div>
            ) : null}
          </div>

          <div className="panel" style={{ marginTop: 12 }}>
            <div className="panelHeader">
              <div className="panelTitle">Preview</div>
              <div className="panelMetaRow">
                <span className="chip">{Math.max(detectedLabels.length, 0)} páginas</span>
                <span className="chip">{widthCm.toFixed(2)}×{heightCm.toFixed(2)} cm</span>
                <span className="chip">600 DPI</span>
                <span
                  className={
                    previewState === "ready"
                      ? "badge badgeOk"
                      : previewState === "stale"
                        ? "badge badgeWarn"
                        : previewState === "loading"
                          ? "badge"
                          : "badge"
                  }
                >
                  {previewState === "ready"
                    ? "Atualizado"
                    : previewState === "stale"
                      ? "Desatualizado"
                      : previewState === "loading"
                        ? "Gerando…"
                        : "Sem preview"}
                </span>
              </div>
            </div>

            <div className="previewBox">
              {previewUrl ? (
                <iframe className="previewFrame" src={previewUrl} title="Pré-visualização do PDF" />
              ) : (
                <div className="previewPlaceholder">Clique em “Gerar preview” para ver o resultado.</div>
              )}

              {previewState === "loading" ? (
                <div className="previewOverlay">Gerando preview…</div>
              ) : null}
            </div>

            <div className="actions" style={{ marginTop: 12 }}>
              <button
                className={downloadButtonClass}
                onClick={onDownload}
                disabled={!canRefresh || !previewUrl || isPreviewStale}
              >
                Baixar PDF
              </button>
            </div>
          </div>
        </div>

        {error ? <div className="alert" style={{ marginTop: 12 }}>{error}</div> : null}

        <div className="footer">
          API: {process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000"}
        </div>
      </section>
    </main>
  );
}
