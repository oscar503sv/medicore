"""Minor procedures router: the clinic's catalog, the worklist, a patient's procedures and
each procedure's lifecycle (progress, consent, sign, cancel, amend)."""

from __future__ import annotations

from dataclasses import fields

from fastapi import APIRouter

from medicore.application.common.fees import can_price
from medicore.application.ports.clock import Clock as ClockPort
from medicore.application.use_cases.fees import SetProcedureFee
from medicore.application.use_cases.procedures import (
    AmendProcedure,
    CancelProcedure,
    CreateProcedure,
    CreateProcedureCommand,
    CreateProcedureType,
    GetPatientProcedures,
    GetProcedure,
    GetProcedureCatalog,
    GetProcedureWorklist,
    ProcedureTypeCommand,
    RecordProcedureConsent,
    SaveProcedureProgress,
    SetProcedureTypeActive,
    SignProcedure,
    UpdateProcedureType,
    can_read_procedure_clinical,
)
from medicore.domain.entities.patient import Patient
from medicore.domain.entities.procedure import Procedure, ProcedureProgress, ProcedureType
from medicore.domain.shared.identifiers import (
    AppointmentId,
    PatientId,
    ProcedureId,
    ProcedureTypeId,
)
from medicore.domain.value_objects.fee import fee
from medicore.presentation.dependencies import Actor, Clock, UoW
from medicore.presentation.schemas.fees import ProcedureChargeRequest
from medicore.presentation.schemas.procedures import (
    ActiveRequest,
    AmendRequest,
    ConsentRequest,
    CreateProcedureRequest,
    ProcedureDetailResponse,
    ProcedureResponse,
    ProcedureTypeRequest,
    ProcedureTypeResponse,
    ProcedureWorklistResponse,
    ProgressRequest,
    ReasonRequest,
)
from medicore.presentation.serializers import UserNames, ser_charge, ser_money

router = APIRouter(prefix="/procedures", tags=["procedures"])

_PROGRESS_FIELDS = [f.name for f in fields(ProcedureProgress)]
# What a reader without clinical access gets in place of the checklist, the vitals, the note
# and the specimen: the response keeps its shape, the content stays out.
_REDACTED_PROGRESS = {f.name: f.default for f in fields(ProcedureProgress)}


def _ser_type(t: ProcedureType) -> dict:
    return {
        "id": str(t.id), "name": t.name, "performer": str(t.performer),
        "requires_consent": t.requires_consent, "follow_up_days": t.follow_up_days,
        "takes_specimen": t.takes_specimen, "technique_template": t.technique_template,
        "instructions_template": t.instructions_template, "active": t.active,
        "price": ser_money(t.price),
    }


def _ser(p: Procedure, name: UserNames, clinical: bool) -> dict:
    """``clinical`` False keeps the logistics (type, status, dates, consent paperwork,
    charge) and leaves out the clinical content (see ``can_read_procedure_clinical``)."""
    return {
        "id": str(p.id),
        "patient_id": str(p.patient_id),
        "type_id": str(p.type_id),
        "type_name": p.type_name,
        "performer": str(p.performer),
        "requires_consent": p.requires_consent,
        "source": str(p.source),
        "indication": p.indication,
        "ordered_by_name": name(p.ordered_by_id),
        "created_by_name": name(p.created_by_id),
        "follow_up_days": p.follow_up_days,
        "takes_specimen": p.takes_specimen,
        "consultation_id": str(p.consultation_id) if p.consultation_id else None,
        "appointment_id": str(p.appointment_id) if p.appointment_id else None,
        "created_at": p.created_at,
        "status": str(p.status),
        "consent_signer": p.consent_signer,
        "consent_relationship": p.consent_relationship,
        "consent_witness": p.consent_witness,
        "consent_at": p.consent_at,
        "consent_by_name": name(p.consent_by_id),
        "clinical": clinical,
        **({f: getattr(p, f) for f in _PROGRESS_FIELDS} if clinical else _REDACTED_PROGRESS),
        "started_at": p.started_at,
        "performed_at": p.performed_at,
        "performed_by_name": name(p.performed_by_id),
        "follow_up_on": p.follow_up_on,
        "cancelled_at": p.cancelled_at,
        "cancelled_by_name": name(p.cancelled_by_id),
        "cancel_reason": p.cancel_reason,
        "amendments": [
            {"at": a.at, "by_name": name(a.by_id), "text": a.text, "reason": a.reason}
            for a in p.amendments
        ] if clinical else [],
        **ser_charge(p.charge),
        "fee_included": p.fee_included,
    }


def _ser_patient(p: Patient) -> dict:
    return {
        "id": str(p.id), "code": p.code, "name": p.full_name, "age": p.age(),
        "allergies": list(p.allergies),
    }


def _type_cmd(body: ProcedureTypeRequest) -> ProcedureTypeCommand:
    return ProcedureTypeCommand(
        name=body.name, performer=body.performer, requires_consent=body.requires_consent,
        follow_up_days=body.follow_up_days, takes_specimen=body.takes_specimen,
        technique_template=body.technique_template,
        instructions_template=body.instructions_template,
        price=fee(body.price) if body.price is not None else None,
    )


# ── catalog ───────────────────────────────────────────────────────────────────────────────
@router.get("/catalog", response_model=list[ProcedureTypeResponse])
def catalog(actor: Actor, uow: UoW, clock: Clock):
    return [_ser_type(t) for t in GetProcedureCatalog(uow, clock).execute(actor)]


@router.post("/catalog", response_model=ProcedureTypeResponse, status_code=201)
def create_type(body: ProcedureTypeRequest, actor: Actor, uow: UoW, clock: Clock):
    return _ser_type(CreateProcedureType(uow, clock).execute(actor, _type_cmd(body)))


@router.put("/catalog/{type_id}", response_model=ProcedureTypeResponse)
def update_type(type_id: str, body: ProcedureTypeRequest, actor: Actor, uow: UoW, clock: Clock):
    kind = UpdateProcedureType(uow, clock).execute(
        actor, ProcedureTypeId.parse(type_id), _type_cmd(body)
    )
    return _ser_type(kind)


@router.post("/catalog/{type_id}/active", response_model=ProcedureTypeResponse)
def set_type_active(type_id: str, body: ActiveRequest, actor: Actor, uow: UoW, clock: Clock):
    kind = SetProcedureTypeActive(uow, clock).execute(
        actor, ProcedureTypeId.parse(type_id), body.active
    )
    return _ser_type(kind)


# ── reads ─────────────────────────────────────────────────────────────────────────────────
@router.get("/worklist", response_model=ProcedureWorklistResponse)
def worklist(actor: Actor, uow: UoW, clock: Clock):
    with uow:
        wl = GetProcedureWorklist(uow, clock).execute(actor)
        name = UserNames(uow)
        clinical = can_read_procedure_clinical(actor)

        def item(i) -> dict:
            return {"patient": _ser_patient(i.patient),
                    "procedure": _ser(i.procedure, name, clinical)}

        return {
            "now": wl.now,
            "pending": [item(i) for i in wl.pending],
            "today": [
                {
                    "appointment_id": str(i.appointment.id),
                    "scheduled_start": i.appointment.scheduled_start,
                    "status": str(i.appointment.status),
                    "reason": i.appointment.reason,
                    "doctor_name": name(i.appointment.doctor_id),
                    "patient": _ser_patient(i.patient),
                    "procedure": _ser(i.procedure, name, clinical) if i.procedure else None,
                }
                for i in wl.today
            ],
            "done": [item(i) for i in wl.done],
        }


@router.get("/patients/{patient_id}", response_model=list[ProcedureResponse])
def patient_procedures(patient_id: str, actor: Actor, uow: UoW):
    with uow:
        items = GetPatientProcedures(uow).execute(actor, PatientId.parse(patient_id))
        name = UserNames(uow)
        clinical = can_read_procedure_clinical(actor)
        return [_ser(p, name, clinical) for p in items]


def _detail(uow, actor, procedure_id: ProcedureId, clock: ClockPort | None = None) -> dict:
    """The refreshed detail. Only the GET passes ``clock``, so the read is audited; the
    lifecycle endpoints already logged their write."""
    with uow:
        view = GetProcedure(uow, clock).execute(actor, procedure_id)
        return {
            "procedure": _ser(view.procedure, UserNames(uow), view.clinical),
            "patient": _ser_patient(view.patient),
            "technique_template": view.kind.technique_template if view.kind else None,
            "instructions_template": view.kind.instructions_template if view.kind else None,
            "allergy_conflicts": view.allergy_conflicts,
            "fee_editable": can_price(actor, view.procedure.ordered_by_id),
        }


@router.get("/{procedure_id}", response_model=ProcedureDetailResponse)
def get_procedure(procedure_id: str, actor: Actor, uow: UoW, clock: Clock):
    return _detail(uow, actor, ProcedureId.parse(procedure_id), clock)


# ── lifecycle (each returns the refreshed detail) ─────────────────────────────────────────
@router.post("", response_model=ProcedureDetailResponse, status_code=201)
def create_procedure(body: CreateProcedureRequest, actor: Actor, uow: UoW, clock: Clock):
    procedure = CreateProcedure(uow, clock).execute(actor, CreateProcedureCommand(
        patient_id=PatientId.parse(body.patient_id), type_id=ProcedureTypeId.parse(body.type_id),
        indication=body.indication,
        appointment_id=AppointmentId.parse(body.appointment_id) if body.appointment_id else None,
    ))
    return _detail(uow, actor, procedure.id)


@router.put("/{procedure_id}", response_model=ProcedureDetailResponse)
def save_progress(procedure_id: str, body: ProgressRequest, actor: Actor, uow: UoW,
                  clock: Clock):
    pid = ProcedureId.parse(procedure_id)
    SaveProcedureProgress(uow, clock).execute(
        actor, pid, ProcedureProgress(**body.model_dump(include=set(_PROGRESS_FIELDS)))
    )
    return _detail(uow, actor, pid)


@router.post("/{procedure_id}/consent", response_model=ProcedureDetailResponse)
def record_consent(procedure_id: str, body: ConsentRequest, actor: Actor, uow: UoW,
                   clock: Clock):
    pid = ProcedureId.parse(procedure_id)
    RecordProcedureConsent(uow, clock).execute(
        actor, pid, body.signer, body.relationship, body.witness
    )
    return _detail(uow, actor, pid)


@router.post("/{procedure_id}/sign", response_model=ProcedureDetailResponse)
def sign(procedure_id: str, actor: Actor, uow: UoW, clock: Clock):
    pid = ProcedureId.parse(procedure_id)
    SignProcedure(uow, clock).execute(actor, pid)
    return _detail(uow, actor, pid)


@router.post("/{procedure_id}/cancel", response_model=ProcedureDetailResponse)
def cancel(procedure_id: str, body: ReasonRequest, actor: Actor, uow: UoW, clock: Clock):
    pid = ProcedureId.parse(procedure_id)
    CancelProcedure(uow, clock).execute(actor, pid, body.reason)
    return _detail(uow, actor, pid)


@router.post("/{procedure_id}/amendments", response_model=ProcedureDetailResponse)
def amend(procedure_id: str, body: AmendRequest, actor: Actor, uow: UoW, clock: Clock):
    pid = ProcedureId.parse(procedure_id)
    AmendProcedure(uow, clock).execute(actor, pid, body.text, body.reason)
    return _detail(uow, actor, pid)


@router.put("/{procedure_id}/fee", response_model=ProcedureDetailResponse)
def set_fee(procedure_id: str, body: ProcedureChargeRequest, actor: Actor, uow: UoW,
            clock: Clock):
    pid = ProcedureId.parse(procedure_id)
    SetProcedureFee(uow, clock).execute(
        actor, pid, included=body.included,
        charged=fee(body.amount) if body.amount is not None else None, note=body.note,
    )
    return _detail(uow, actor, pid)
