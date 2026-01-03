export type ConvertResult = {
  ok: boolean;
  error?: string;
};

export type ConvertOptions = {
  dpi?: number;
  source_dpi?: number;
  width_cm?: number;
  height_cm?: number;
};

export type ConvertBatchOptions = ConvertOptions;

export type BatchJobStartResponse = {
  job_id: string;
  total: number;
};

export type BatchJobStatus = {
  id: string;
  status: "queued" | "running" | "done" | "error";
  total: number;
  done: number;
  error?: string;
};

function getApiBaseUrl(): string {
  return process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
}

export async function convertZplToPdf(zpl: string, options: ConvertOptions = {}): Promise<Blob> {
  const res = await fetch(`${getApiBaseUrl()}/convert/zpl-to-pdf`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({ zpl, ...options })
  });

  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(text || `Falha na conversão (HTTP ${res.status}) em ${res.url}`);
  }

  return await res.blob();
}

export async function convertZplsToMultipagePdf(
  zpls: string[],
  options: ConvertBatchOptions = {}
): Promise<Blob> {
  const res = await fetch(`${getApiBaseUrl()}/convert/zpl-to-pdf-multipage`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({ zpls, ...options })
  });

  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(text || `Falha na conversão (HTTP ${res.status}) em ${res.url}`);
  }

  return await res.blob();
}

export async function startMultipageJob(
  zpls: string[],
  options: ConvertBatchOptions = {}
): Promise<BatchJobStartResponse> {
  const res = await fetch(`${getApiBaseUrl()}/convert/zpl-to-pdf-multipage/async`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({ zpls, ...options })
  });

  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(text || `Falha ao iniciar job (HTTP ${res.status}) em ${res.url}`);
  }

  return await res.json();
}

export async function getMultipageJobStatus(jobId: string): Promise<BatchJobStatus> {
  const res = await fetch(`${getApiBaseUrl()}/convert/jobs/${encodeURIComponent(jobId)}`, {
    method: "GET"
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(text || `Falha ao consultar job (HTTP ${res.status}) em ${res.url}`);
  }
  return await res.json();
}

export async function downloadMultipageJobPdf(jobId: string): Promise<Blob> {
  const res = await fetch(`${getApiBaseUrl()}/convert/jobs/${encodeURIComponent(jobId)}/pdf`, {
    method: "GET"
  });

  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(text || `Falha ao baixar PDF (HTTP ${res.status}) em ${res.url}`);
  }

  return await res.blob();
}
