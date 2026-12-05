from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, Field

class LoginRequest(BaseModel):
    username: str
    password: str

class OrderCreate(BaseModel):
    order_no: str
    order_line_no: str | None = None
    customer_id: str
    product_id: str
    order_quantity: Decimal = Field(gt=0)
    quantity_unit: str
    customer_due_time: datetime | None = None
    material_ready_status: str = 'UNKNOWN'
    specification: str | None = None
    material_code: str | None = None
    route_id: str | None = None
    route_code: str | None = None
    expected_arrival_time: datetime | None = None
    sales_order_no: str | None = None
    remark: str | None = None
    order_type: str | None = None

class ScheduleRunRequest(BaseModel):
    order_ids: list[str] = Field(default_factory=list)
    rule_version_id: str | None = None
    algorithm_mode: str = 'quick'
    pending_only: bool = False
    source_version_id: str | None = None
    require_ready: bool = False

class AdoptRequest(BaseModel):
    expected_version: int = Field(..., ge=1)

class RollingRequest(BaseModel):
    schedule_version_id: str
    task_ids: list[str] = Field(default_factory=list)

class RollingReplanRequest(RollingRequest):
    preview: bool = False
    selection_token: str | None = None
    excluded_order_ids: list[str] = Field(default_factory=list)

class MesEventRequest(BaseModel):
    eventId: str | None = None
    idempotencyKey: str = Field(min_length=1)
    taskId: str = Field(min_length=1)
    eventType: str = Field(pattern='^(report|completed|started|paused|device_fault|device_recovered)$')
    eventTime: datetime
    reportQuantity: Decimal = Field(default=Decimal('0'), ge=0)
    orderId: str | None = None
    orderProcessId: str | None = None
    equipmentStatus: str | None = None
