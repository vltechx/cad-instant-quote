// Types mirror ../api/app/models.py. Keep the two in sync by hand.
// (A bigger project would generate these from the API's OpenAPI schema at /openapi.json.)

export type Material = 'PA12' | 'RESIN';
export type Process = 'SLS' | 'SLA';
export type Severity = 'error' | 'warning';
/** TOO_THIN is dfm-v2's bounding-box check; dfm-v3 replaced it with THIN_WALLS (old results still have it). */
export type WarningCode =
  | 'EXCEEDS_BUILD_VOLUME'
  | 'NOT_WATERTIGHT'
  | 'FLOATING_PARTS'
  | 'INCONSISTENT_NORMALS'
  | 'THIN_WALLS'
  | 'TOO_THIN';
export type CheckStatus = 'passed' | 'warning' | 'error';
export type FileStatus = 'awaiting_upload' | 'uploaded' | 'analyzing' | 'analyzed' | 'failed';
export type QuoteStatus = 'processing' | 'ready' | 'failed' | 'expired';

/** [x, y, z] in millimetres. */
export type Vector3 = [number, number, number];

export interface BoundingBox {
  min: Vector3;
  max: Vector3;
  size: Vector3;
}

export interface DfmWarning {
  code: WarningCode;
  severity: Severity; // "error" = no quote; "warning" = may cause problems
  message: string;
}

/** One DFM check that ran (dfm-v2 on). A failed check has a warning with the same code. */
export interface DfmCheck {
  code: WarningCode;
  title: string;
  status: CheckStatus;
  /** A caveat on a passed check, e.g. "Passed on a sample of 250,000 of 480,000 triangles." */
  note?: string | null;
}

/** Wall thickness per triangle, from a ray cast inward from each one (dfm-v3). */
export interface WallThickness {
  min_mm: number | null;
  threshold_mm: number;
  max_measured_mm: number;
  step_mm: number;
  thin_triangles: number;
  skipped_triangles: number;
  /** False when some faces point inward: their rays went the wrong way. */
  reliable: boolean;
  /** Only a sample of a huge mesh's triangles was measured. */
  sampled: boolean;
  /** Triangles a ray was cast from. */
  measured_triangles: number;
  /** Base64, one byte per triangle in file order: value × step_mm; 254 thick, 255 not measured. Null if not kept. */
  values: string | null;
}

export interface Analysis {
  volume_mm3: number;
  surface_area_mm2: number;
  bounding_box: BoundingBox;
  watertight: boolean;
  triangle_count: number;
  warnings: DfmWarning[];
  source_format?: 'stl' | 'step';
  hole_count?: number | null;
  /** Every check run, in display order. Missing or empty for analyses made under dfm-v1. */
  checks?: DfmCheck[];
  /** dfm-v3 on. */
  wall_thickness?: WallThickness | null;
}

/** 201 from POST /v1/files. */
export interface CreateFileResponse {
  file_id: string;
  status: FileStatus;
  upload_url: string;
  upload_method: 'POST';
  upload_fields: Record<string, string>;
  expires_at: string;
}

/** 200 from GET /v1/files/{id}. */
export interface FileResponse {
  file_id: string;
  name: string;
  size_bytes: number;
  content_type: string;
  status: FileStatus;
  created_at: string;
  updated_at: string;
  sha256: string | null;
  dfm_version: string | null;
  analysis: Analysis | null;
  error: string | null;
}

/** A FAKE price for one file. Invented rates, for learning only. */
export interface Quote {
  is_fake: true;
  disclaimer: string;
  material: Material;
  material_name: string;
  quantity: number;
  volume_cm3: number;
  usd_per_cm3: number;
  unit_price_usd: number;
  setup_fee_usd: number;
  total_usd: number;
  lead_time_days: number;
}

export interface CreateQuoteRequest {
  file_ids: string[];
  material: Material;
  process: Process;
  quantity: number;
}

/** 202 from POST /v1/quotes. */
export interface CreateQuoteResponse {
  quote_id: string;
  status: QuoteStatus;
  status_url: string;
}

export interface QuoteLine {
  file_id: string;
  file_name: string;
  quote: Quote;
}

export interface FileWarning extends DfmWarning {
  file_id: string;
}

/** 200 from GET /v1/quotes/{id}. Prices are null until status is "ready". */
export interface QuoteResponse {
  quote_id: string;
  status: QuoteStatus;
  file_ids: string[];
  material: Material;
  process: Process;
  quantity: number;
  created_at: string;
  is_fake: true;
  disclaimer: string;
  unit_price_usd: number | null;
  total_usd: number | null;
  lead_time_days: number | null;
  lines: QuoteLine[];
  warnings: FileWarning[];
  valid_until: string | null;
  dfm_version: string | null;
  error: string | null;
}

export const MATERIALS: { value: Material; label: string; process: Process }[] = [
  { value: 'PA12', label: 'Nylon PA12', process: 'SLS' },
  { value: 'RESIN', label: 'Standard resin', process: 'SLA' },
];
export const MIN_QUANTITY = 1;
export const MAX_QUANTITY = 1000;

/** Largest upload, as in the API (MAX_UPLOAD_BYTES in app/config.py). Checked here first, so a big file isn't sent. */
export const MAX_UPLOAD_MB = 25;

/** Null if the file may be uploaded, else the same message the API gives (the size rounded up to 0.1 MB). */
export function tooLargeMessage(sizeBytes: number): string | null {
  if (sizeBytes <= MAX_UPLOAD_MB * 1024 * 1024) return null;
  const megabytes = Math.ceil((sizeBytes / (1024 * 1024)) * 10) / 10;
  return `File is too large: ${megabytes.toFixed(1)} MB. The limit is ${MAX_UPLOAD_MB} MB.`;
}
