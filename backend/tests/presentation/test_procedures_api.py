"""API tests: procedures endpoints (catalog, lifecycle, consultation orders, permissions)."""

from __future__ import annotations

from tests.presentation.conftest import PASSWORD, bearer_login


def _catalog(client, headers) -> dict[str, dict]:
    resp = client.get("/api/v1/procedures/catalog", headers=headers)
    assert resp.status_code == 200, resp.text
    return {t["name"]: t for t in resp.json()}


def _nurse(seed, client):
    return bearer_login(client, "/api/v1/auth/login", {
        "slug": str(seed.tenant.slug), "email": seed.nurse.email, "password": PASSWORD})


def test_procedure_lifecycle(seed, client, auth_headers):
    types = _catalog(client, auth_headers)
    suture = types["Sutura de herida"]
    assert suture["requires_consent"] and suture["technique_template"]
    resp = client.post("/api/v1/procedures", json={
        "patient_id": str(seed.patient.id), "type_id": suture["id"],
        "indication": "Herida en mano izquierda"}, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    detail = resp.json()
    pid = detail["procedure"]["id"]
    assert detail["technique_template"] == suture["technique_template"]

    resp = client.post(f"/api/v1/procedures/{pid}/sign", headers=auth_headers)
    assert resp.status_code == 422 and resp.json()["code"] == "procedure.consent_required"
    resp = client.post(f"/api/v1/procedures/{pid}/consent", json={
        "signer": "Ana Pérez", "witness": "Lucía Méndez"}, headers=auth_headers)
    assert resp.json()["procedure"]["consent_by_name"]
    resp = client.put(f"/api/v1/procedures/{pid}", json={
        "allergies_reviewed": True, "technique": "4 puntos simples", "bp_before": "118/76",
        "specimen_sent": False}, headers=auth_headers)
    assert resp.json()["procedure"]["status"] == "in_progress"
    resp = client.post(f"/api/v1/procedures/{pid}/sign", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    done = resp.json()["procedure"]
    assert done["status"] == "completed" and done["follow_up_on"] and done["performed_by_name"]

    for resp in (
        client.put(f"/api/v1/procedures/{pid}", json={"technique": "x"}, headers=auth_headers),
        client.post(f"/api/v1/procedures/{pid}/sign", headers=auth_headers),
        client.post(f"/api/v1/procedures/{pid}/consent", json={
            "signer": "Ana Pérez", "witness": "Lucía Méndez"}, headers=auth_headers),
        client.post(f"/api/v1/procedures/{pid}/cancel", json={"reason": "x"},
                    headers=auth_headers),
    ):
        assert resp.status_code == 409 and resp.json()["code"] == "procedure.already_signed"
    resp = client.post(f"/api/v1/procedures/{pid}/amendments", json={
        "text": "Fueron 5 puntos", "reason": "Conteo"}, headers=auth_headers)
    assert resp.json()["procedure"]["amendments"][0]["by_name"]

    wl = client.get("/api/v1/procedures/worklist", headers=auth_headers).json()
    assert [i["procedure"]["id"] for i in wl["done"]] == [pid] and wl["pending"] == []
    mine = client.get(f"/api/v1/procedures/patients/{seed.patient.id}", headers=auth_headers)
    assert [p["id"] for p in mine.json()] == [pid]


def test_nurse_scope_and_reception_read_only(seed, client, auth_headers, receptionist_headers):
    types = _catalog(client, auth_headers)
    nurse = _nurse(seed, client)
    def create(name, headers):
        body = {"patient_id": str(seed.patient.id), "indication": "Control",
                "type_id": types[name]["id"]}
        return client.post("/api/v1/procedures", json=body, headers=headers)

    resp = create("Biopsia de piel", nurse)
    assert resp.status_code == 403 and resp.json()["code"] == "procedure.doctor_only"
    assert create("Lavado de oído", nurse).status_code == 201
    wl = client.get("/api/v1/procedures/worklist", headers=receptionist_headers)
    assert wl.status_code == 200
    assert create("Lavado de oído", receptionist_headers).status_code == 403


def test_reception_sees_the_logistics_not_the_note(seed, client, auth_headers,
                                                     receptionist_headers):
    types = _catalog(client, auth_headers)
    resp = client.post("/api/v1/procedures", json={
        "patient_id": str(seed.patient.id), "type_id": types["Biopsia de piel"]["id"],
        "indication": "Lesión en espalda"}, headers=auth_headers)
    pid = resp.json()["procedure"]["id"]
    client.put(f"/api/v1/procedures/{pid}", json={
        "allergies_reviewed": True, "findings": "Lesión pigmentada de 6 mm",
        "specimen_sent": True, "specimen_description": "Fragmento de piel"},
        headers=auth_headers)

    doctor_view = client.get(f"/api/v1/procedures/{pid}", headers=auth_headers).json()
    assert doctor_view["procedure"]["clinical"] is True
    assert doctor_view["procedure"]["findings"] == "Lesión pigmentada de 6 mm"

    reception = client.get(f"/api/v1/procedures/{pid}", headers=receptionist_headers).json()
    p = reception["procedure"]
    assert p["clinical"] is False and p["status"] == doctor_view["procedure"]["status"]
    assert p["findings"] is None and p["specimen_description"] is None
    assert p["specimen_sent"] is False and p["amendments"] == []
    listed = client.get(f"/api/v1/procedures/patients/{seed.patient.id}",
                        headers=receptionist_headers).json()
    assert [x["findings"] for x in listed] == [None]
    wl = client.get("/api/v1/procedures/worklist", headers=receptionist_headers).json()
    assert all(i["procedure"]["findings"] is None for i in wl["pending"])

    resp = client.get(f"/api/v1/print/procedures/{pid}?document=pathology",
                      headers=receptionist_headers)
    assert resp.status_code == 403 and resp.json()["code"] == "procedure.clinical_forbidden"


def test_catalog_admin_only(seed, client, auth_headers, admin_headers):
    body = {"name": "Taponamiento nasal", "performer": "doctor", "follow_up_days": 2}
    assert client.post("/api/v1/procedures/catalog", json=body,
                       headers=auth_headers).status_code == 403
    resp = client.post("/api/v1/procedures/catalog", json=body, headers=admin_headers)
    assert resp.status_code == 201, resp.text
    tid = resp.json()["id"]
    resp = client.post("/api/v1/procedures/catalog", json=body, headers=admin_headers)
    assert resp.json()["code"] == "procedure.name_taken"
    resp = client.post(f"/api/v1/procedures/catalog/{tid}/active", json={"active": False},
                       headers=admin_headers)
    assert resp.json()["active"] is False
    resp = client.put(f"/api/v1/procedures/catalog/{tid}",
                      json={**body, "performer": "doctor_or_nurse"}, headers=admin_headers)
    assert resp.json()["performer"] == "doctor_or_nurse" and resp.json()["active"] is False


def test_a_cancelled_procedure_answers_closed_not_already_signed(seed, client, auth_headers):
    types = _catalog(client, auth_headers)
    resp = client.post("/api/v1/procedures", json={
        "patient_id": str(seed.patient.id), "indication": "Control",
        "type_id": types["Lavado de oído"]["id"]}, headers=auth_headers)
    pid = resp.json()["procedure"]["id"]
    resp = client.post(f"/api/v1/procedures/{pid}/cancel", json={"reason": "No vino"},
                       headers=auth_headers)
    assert resp.status_code == 200, resp.text
    resp = client.put(f"/api/v1/procedures/{pid}", json={"technique": "x"}, headers=auth_headers)
    assert resp.status_code == 422 and resp.json()["code"] == "procedure.closed"
