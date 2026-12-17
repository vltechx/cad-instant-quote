"""Pydantic models for API requests, responses and stored records. FastAPI turns these into the OpenAPI schema shown in /docs."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Material = Literal["PA12", "RESIN"]
Severity = Literal["error", "warning"]
# TOO_THIN (bounding box under 1 mm) was dfm-v2; dfm-v3 replaced it with THIN_WALLS. Kept so stored v2 results parse.
WarningCode = Literal[
    "EXCEEDS_BUILD_VOLUME", "NOT_WATERTIGHT", "FLOATING_PARTS", "INCONSISTENT_NORMALS", "THIN_WALLS", "TOO_THIN"
]
CheckStatus = Literal["passed", "warning", "error"]

# Exactly three numbers: [x, y, z] in millimetres.
Vector3 = Annotated[list[float], Field(min_length=3, max_length=3)]


class BoundingBox(BaseModel):
    """Smallest X/Y/Z-aligned box around the part, in mm."""

    min: Vector3 = Field(description="[x, y, z] of the lowest corner, in mm.", examples=[[0.0, 0.0, 0.0]])
    max: Vector3 = Field(description="[x, y, z] of the highest corner, in mm.", examples=[[10.0, 10.0, 10.0]])
    size: Vector3 = Field(description="[x, y, z] width, depth and height, in mm.", examples=[[10.0, 10.0, 10.0]])


class DfmWarning(BaseModel):
    """One design-for-manufacturing problem found in the part."""

    code: WarningCode = Field(description="Stable, machine-readable id for clients to switch on.")
    severity: Severity = Field(description='"error" = cannot be made as-is (no quote). "warning" = may cause problems.')
    message: str = Field(description="Human-readable explanation.")

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "code": "NOT_WATERTIGHT",
                    "severity": "warning",
                    "message": "Mesh has holes or gaps, so it is not a closed solid. "
                    "It may not print correctly, and the reported volume is unreliable.",
                }
            ]
        }
    )


class DfmCheck(BaseModel):
    """One DFM check that was run, and how the part did. A failed check has a matching warning (same code)."""

    code: WarningCode = Field(description="The warning code this check raises when it fails.")
    title: str = Field(description="What the check looks for, phrased as the good outcome.", examples=["Closed solid"])
    status: CheckStatus = Field(description='"passed", or the severity of the warning it raised.')
    note: str | None = Field(
        default=None,
        description="A caveat on a passed check.",
        examples=["Passed on a sample of 250,000 of 480,000 triangles."],
    )


class WallThickness(BaseModel):
    """Wall thickness per triangle, from a ray cast inward from each one (dfm-v3)."""

    min_mm: float | None = Field(description="Thinnest wall found, in mm. Null if nothing was measured.", examples=[0.6])
    threshold_mm: float = Field(description="Walls thinner than this are flagged.", examples=[1.0])
    max_measured_mm: float = Field(description="Rays stop here; anything thicker counts as thick.", examples=[10.0])
    step_mm: float = Field(description="Resolution of `values`: each byte × step_mm.", examples=[0.05])
    thin_triangles: int = Field(ge=0, description="Triangles thinner than the threshold.", examples=[24])
    skipped_triangles: int = Field(ge=0, description="Zero-area triangles: no normal, so not measured.", examples=[0])
    reliable: bool = Field(description="False when some faces point inward: their rays go the wrong way.")
    sampled: bool = Field(default=False, description="True when only a sample of a huge mesh's triangles was measured.")
    measured_triangles: int = Field(default=0, ge=0, description="Triangles a ray was cast from.", examples=[1200])
    values: str | None = Field(
        default=None,
        description=(
            "Base64, one byte per triangle in file order: 0-200 = value × step_mm, 254 = thick (or no wall found), "
            "255 = not measured. Null for STEP files and for meshes too big to store."
        ),
    )


class Quote(BaseModel):
    """A FAKE price for printing the part. Invented rates, for learning only."""

    is_fake: Literal[True] = Field(default=True, description="Always true. This is not a real price.")
    disclaimer: str = Field(examples=["FAKE QUOTE for a learning project. Not a real price or offer."])
    material: Material = Field(description="Material code that was priced.")
    material_name: str = Field(examples=["Nylon PA12 (SLS)"])
    quantity: int = Field(ge=1, examples=[1])
    volume_cm3: float = Field(ge=0, description="Part volume in cm³ (1 cm³ = 1000 mm³).", examples=[1.0])
    usd_per_cm3: float = Field(ge=0, description="Material rate used.", examples=[0.3])
    unit_price_usd: float = Field(ge=0, description="Material cost of one part.", examples=[0.3])
    setup_fee_usd: float = Field(ge=0, description="Charged once per order.", examples=[25.0])
    total_usd: float = Field(ge=0, description="setup_fee_usd + unit_price_usd × quantity.", examples=[25.3])
    lead_time_days: int = Field(ge=1, examples=[5])


class Analysis(BaseModel):
    """Geometry facts and DFM warnings for one STL file. STL has no units; we assume mm."""

    volume_mm3: float = Field(ge=0, description="Enclosed volume. Unreliable if not watertight.", examples=[1000.0])
    surface_area_mm2: float = Field(ge=0, examples=[600.0])
    bounding_box: BoundingBox
    watertight: bool = Field(description="True if the mesh is a closed solid with no holes.", examples=[True])
    triangle_count: int = Field(ge=1, examples=[12])
    warnings: list[DfmWarning] = Field(description="Empty when no problems were found.")
    # Added in cad-instant-quote (phase 9). Defaults keep STL results exactly as before.
    source_format: Literal["stl", "step"] = Field(default="stl", description="STEP sizes are exact; STL is triangles.")
    hole_count: int | None = Field(default=None, description="Round through/blind holes. STEP only; null for STL.")
    # Added in dfm-v2: every check that ran, passed or not. Empty in analyses stored under dfm-v1.
    checks: list[DfmCheck] = Field(default_factory=list, description="Every DFM check run, in display order.")
    # Added in dfm-v3. Null in older analyses.
    wall_thickness: WallThickness | None = Field(default=None, description="Thickness map for the THIN_WALLS check.")


# ---------------------------------------------------------------------------------------------
# cad-instant-quote: files and quotes. The models above are copied from part-analyzer-api.
# "Request"/"Response" models are the public API contract; "Record" models are what we store.
# ---------------------------------------------------------------------------------------------

FileStatus = Literal["awaiting_upload", "uploaded", "analyzing", "analyzed", "failed"]
QuoteStatus = Literal["processing", "ready", "failed", "expired"]
Process = Literal["SLS", "SLA"]

# Each material is made by exactly one process in this fake shop.
MATERIAL_PROCESS: dict[Material, Process] = {"PA12": "SLS", "RESIN": "SLA"}

MAX_FILES_PER_QUOTE = 10
MAX_QUANTITY = 1000
MAX_ID_LENGTH = 64  # real IDs are 36 characters ("fil_" + 32 hex); DynamoDB rejects keys over 2 KB with a 500

# A file or quote ID sent by the client. Too long is 422; the right length but unknown is still 404.
ResourceId = Annotated[str, Field(min_length=1, max_length=MAX_ID_LENGTH)]


class CreateFileRequest(BaseModel):
    """Body of POST /v1/files. Only metadata: the bytes go straight to storage afterwards."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255, examples=["cube_10mm.stl"])
    size_bytes: int = Field(ge=1, description="Exact file size. The upload link refuses anything bigger.", examples=[1397])
    content_type: str = Field(min_length=1, max_length=100, examples=["model/stl"])


class CreateFileResponse(BaseModel):
    """201 from POST /v1/files: where and how to upload the file."""

    file_id: str = Field(examples=["fil_3f2a9c..."])
    status: FileStatus
    upload_url: str = Field(description="POST a multipart form here: upload_fields first, then the file as `file`.")
    upload_method: Literal["POST"] = "POST"
    upload_fields: dict[str, str] = Field(description="Form fields to send exactly as given (they are signed).")
    expires_at: datetime = Field(description="The upload link stops working after this (15 minutes).")


class FileResponse(BaseModel):
    """200 from GET /v1/files/{id}."""

    file_id: str
    name: str
    size_bytes: int
    content_type: str
    status: FileStatus
    created_at: datetime
    updated_at: datetime
    sha256: str | None = Field(default=None, description="Hash of the uploaded bytes, once analyzed.")
    dfm_version: str | None = Field(default=None, description="Version of the DFM checks that produced `analysis`.")
    analysis: Analysis | None = Field(default=None, description="Present when status is `analyzed`.")
    error: str | None = Field(default=None, description="Why the file failed, when status is `failed`.")


class FileRecord(BaseModel):
    """A stored file. Never returned as-is: it holds the tenant and storage key."""

    file_id: str
    tenant_id: str
    user_id: str
    name: str
    size_bytes: int
    content_type: str
    s3_key: str
    status: FileStatus
    created_at: datetime
    updated_at: datetime
    correlation_id: str
    sha256: str | None = None
    dfm_version: str | None = None
    error: str | None = None

    def to_response(self, analysis: Analysis | None) -> FileResponse:
        return FileResponse(**self.model_dump(include=set(FileResponse.model_fields)), analysis=analysis)


class CreateQuoteRequest(BaseModel):
    """Body of POST /v1/quotes."""

    model_config = ConfigDict(extra="forbid")

    file_ids: list[ResourceId] = Field(min_length=1, max_length=MAX_FILES_PER_QUOTE, examples=[["fil_3f2a9c..."]])
    material: Material = Field(examples=["PA12"])
    process: Process = Field(description="SLS for PA12, SLA for RESIN.", examples=["SLS"])
    quantity: int = Field(ge=1, le=MAX_QUANTITY, description="Parts per file.", examples=[1])

    @model_validator(mode="after")
    def check_combination(self) -> "CreateQuoteRequest":
        expected = MATERIAL_PROCESS[self.material]
        if self.process != expected:
            raise ValueError(f"{self.material} is made with {expected}, not {self.process}.")
        if len(set(self.file_ids)) != len(self.file_ids):
            raise ValueError("file_ids must not repeat. Use quantity for more copies.")
        return self


class CreateQuoteResponse(BaseModel):
    """202 from POST /v1/quotes: the quote is being priced. Poll status_url or listen for quote.ready."""

    quote_id: str = Field(examples=["quo_8b1e4d..."])
    status: QuoteStatus
    status_url: str = Field(examples=["/v1/quotes/quo_8b1e4d..."])


class QuoteLine(BaseModel):
    """The FAKE price for one file."""

    file_id: str
    file_name: str
    quote: Quote


class FileWarning(DfmWarning):
    """A DFM warning, tagged with the file it belongs to."""

    file_id: str


class QuoteResponse(BaseModel):
    """200 from GET /v1/quotes/{id}. Prices are null until status is `ready`."""

    quote_id: str
    status: QuoteStatus
    file_ids: list[str]
    material: Material
    process: Process
    quantity: int
    created_at: datetime
    is_fake: Literal[True] = Field(default=True, description="Always true. This is not a real price.")
    disclaimer: str
    unit_price_usd: float | None = Field(default=None, description="One of each file, without setup fees.")
    total_usd: float | None = Field(default=None, description="Sum of the lines, setup fees included.")
    lead_time_days: int | None = Field(default=None, description="Slowest line.")
    lines: list[QuoteLine] = Field(default_factory=list)
    warnings: list[FileWarning] = Field(default_factory=list)
    valid_until: datetime | None = Field(default=None, description="The price expires after this (7 days).")
    dfm_version: str | None = Field(default=None, description="Version of the DFM checks behind `warnings`.")
    error: str | None = None


class QuoteRecord(QuoteResponse):
    """A stored quote: the response fields plus owner and bookkeeping."""

    tenant_id: str
    user_id: str
    correlation_id: str
    attempts: int = 0
    expires_at: datetime = Field(description="DynamoDB TTL: the record is deleted after this.")

    def to_response(self, now: datetime) -> QuoteResponse:
        response = QuoteResponse(**self.model_dump(include=set(QuoteResponse.model_fields)))
        if response.status == "ready" and response.valid_until and response.valid_until < now:
            response.status = "expired"
        return response


class IdempotencyRecord(BaseModel):
    """(tenant_id, Idempotency-Key) → the quote it created, plus a hash of the request body."""

    tenant_id: str
    key: str
    request_hash: str
    quote_id: str
    expires_at: datetime
