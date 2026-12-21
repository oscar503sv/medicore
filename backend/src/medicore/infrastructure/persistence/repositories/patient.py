"""SQLAlchemy PatientRepository."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import String, and_, literal_column, or_
from sqlalchemy.orm import Session

from medicore.domain.entities.patient import Patient
from medicore.domain.repositories._support import Page, Paging, PatientFilter
from medicore.domain.shared.identifiers import PatientId, TenantId
from medicore.domain.shared.text import fold
from medicore.domain.value_objects.contact_info import ContactInfo
from medicore.infrastructure.persistence.mappers.entities import to_patient
from medicore.infrastructure.persistence.models.patient import (
    PatientModel,
    folded_sql,
    patient_search_sql,
)

_SEARCH_SQL = patient_search_sql("patients.")
# Folded names first, so the order doesn't depend on the database collation; the raw
# columns break ties between names that fold alike.
_NAME_ORDER = (
    literal_column(folded_sql("patients.last_name"), String),
    literal_column(folded_sql("patients.first_name"), String),
    PatientModel.last_name,
    PatientModel.first_name,
)


def _contact_to_json(c: ContactInfo) -> dict:
    return {
        "phone": c.phone,
        "email": c.email,
        "address": c.address,
        "emergency_contact_name": c.emergency_contact_name,
        "emergency_contact_phone": c.emergency_contact_phone,
    }


class SqlPatientRepository:
    def __init__(self, session: Session, tenant_id: TenantId) -> None:
        self._s = session
        self._tid = tenant_id.value

    def _q(self):
        return self._s.query(PatientModel).filter(PatientModel.tenant_id == self._tid)

    def get_by_id(self, patient_id: PatientId) -> Patient | None:
        row = self._q().filter(PatientModel.id == patient_id.value).first()
        return to_patient(row) if row else None

    def _filtered(self, filter: PatientFilter | None):
        q = self._q()
        if filter and filter.status:
            q = q.filter(PatientModel.status == filter.status)
        if filter and filter.doctor_id:
            from uuid import UUID
            q = q.filter(PatientModel.primary_doctor_id == UUID(filter.doctor_id))
        return q

    def list(
        self, filter: PatientFilter | None = None, paging: Paging | None = None
    ) -> Page[Patient]:
        q = self._filtered(filter).order_by(*_NAME_ORDER)
        total = q.count()
        pg = paging or Paging()
        rows = q.offset(pg.offset).limit(pg.limit).all()
        return Page(
            items=[to_patient(r) for r in rows], total=total, offset=pg.offset, limit=pg.limit
        )

    def count_created_since(self, since: datetime) -> int:
        return self._q().filter(PatientModel.created_at >= since).count()

    def search(
        self, query: str, paging: Paging | None = None, filter: PatientFilter | None = None
    ) -> Page[Patient]:
        # Literal SQL identical to the trigram index expressions, so they can be used.
        exprs = {k: literal_column(v, String) for k, v in _SEARCH_SQL.items()}
        name, code, phone = exprs["name"], exprs["code"], exprs["phone"]
        conditions = []
        # Each word on its own: "rosa alvarez" and "alvarez rosa" both match.
        for word in fold(query).split():
            # autoescape neutralizes LIKE wildcards typed into the search box.
            options = [name.contains(word, autoescape=True), code.contains(word, autoescape=True)]
            digits = "".join(ch for ch in word if ch.isdigit())
            if len(digits) >= 3:
                options.append(phone.contains(digits, autoescape=True))
            conditions.append(or_(*options))
        q = self._filtered(filter)
        if conditions:
            q = q.filter(and_(*conditions))
        q = q.order_by(*_NAME_ORDER)
        total = q.count()
        pg = paging or Paging()
        rows = q.offset(pg.offset).limit(pg.limit).all()
        return Page(
            items=[to_patient(r) for r in rows], total=total, offset=pg.offset, limit=pg.limit
        )

    def save(self, patient: Patient) -> None:
        row = self._s.get(PatientModel, patient.id.value)
        if row is None:
            row = PatientModel(id=patient.id.value)
            self._s.add(row)
        row.tenant_id = patient.tenant_id.value
        row.code = patient.code
        row.first_name = patient.first_name
        row.last_name = patient.last_name
        row.sex = str(patient.sex)
        row.date_of_birth = patient.date_of_birth
        row.blood_type = str(patient.blood_type) if patient.blood_type else None
        if patient.primary_doctor_id:
            row.primary_doctor_id = patient.primary_doctor_id.value
        else:
            row.primary_doctor_id = None
        row.status = str(patient.status)
        row.tags = patient.tags
        row.allergies = patient.allergies
        row.contact = _contact_to_json(patient.contact)
        row.created_at = patient.created_at
        row.updated_at = patient.updated_at
