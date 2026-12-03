"""Real PDF text extraction and transactional recovery; SQLite memory only."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import delete, event, select, update
from sqlalchemy.exc import IntegrityError, OperationalError

from app.models import Document, DocumentPage, FileCleanupTask, User, Workspace, WorkspaceMember
from app.parsing.config import ParseSettings
from app.parsing.errors import ExtractionFailed, ParseSuperseded
from app.parsing.extraction import ExtractedText, decode_output
from app.parsing.protocol import PARSER_VERSION, normalize_text
from app.services import document_parsing as service
from app.services.storage_maintenance import run_maintenance, reconcile_key
from app.uploads.storage import LocalStorage
from tests.test_pdf_uploads import uploads, pdf, all_rows


def text_pdf(pages):
    """Small valid PDFs with real text operators and a real ToUnicode map."""
    writer = PdfWriter()
    cmap = DecodedStreamObject()
    cmap.set_data(b"/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        b"/CMapName /Synthetic def\n/CMapType 2 def\n1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
        b"6 beginbfchar\n<80> <6C49>\n<81> <732B>\n<82> <00E9>\n<83> <0000>\n<84> <000D>\n<85> <2028>\nendbfchar\n"
        b"endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n")
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
        NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        NameObject("/ToUnicode"): writer._add_object(cmap),
    })
    for value in pages:
        page = writer.add_blank_page(width=200, height=200)
        if value is None:
            continue
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
        content = DecodedStreamObject()
        lines = value.split(b"\n")
        operators = [b"BT /F1 12 Tf 10 150 Td"]
        for index, line in enumerate(lines):
            if index:
                operators.append(b"0 -20 Td")
            operators.append(b"<" + line.hex().encode("ascii") + b"> Tj")
        operators.append(b"ET")
        content.set_data(b"\n".join(operators))
        page[NameObject("/Contents")] = writer._add_object(content)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.fixture
def parsing(uploads, auth_client, monkeypatch):
    settings = ParseSettings(_env_file=None)
    monkeypatch.setattr(service, "get_upload_settings", lambda: uploads.settings)
    monkeypatch.setattr(service, "get_parse_settings", lambda: settings)
    def create(data=None):
        response = uploads.post(data if data is not None else text_pdf([b"First page", None, b"Last page"]))
        assert response.status_code == 201, response.text
        return response.json()["id"]
    def call(document_id, *, user="A", workspace="A", method="POST", suffix=None, **kwargs):
        path = "/api/v1/workspaces/" + str(uploads.tenants.spaces[workspace]) + "/documents/" + str(document_id)
        path += suffix or ("/parse" if method == "POST" else "/pages")
        headers = {} if user is None else {"Authorization": "Bearer " + uploads.tenants.tokens[user]}
        return getattr(auth_client, method.lower())(path, headers=headers, **kwargs)
    return SimpleNamespace(create=create, call=call, settings=settings, uploads=uploads)


def test_real_text_blank_middle_page_page_numbers_and_bounded_pagination(parsing, uploads):
    document_id = parsing.create()
    before = parsing.call(document_id, method="GET")
    assert before.status_code == 200 and before.json()["status"] == "pending"
    assert before.json()["pages"] == []
    response = parsing.call(document_id)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ready" and body["page_count"] == 3
    assert body["parser_version"] == PARSER_VERSION and body["has_text"] is True
    assert body["text_outcome"] == "extracted" and body["ocr_recommended"] is False
    first = parsing.call(document_id, method="GET", params={"limit": 2}).json()
    assert first["pages"] == [{"page_number": 1, "text": "First page"}, {"page_number": 2, "text": ""}]
    assert first["next_page"] == 2
    last = parsing.call(document_id, method="GET", params={"after_page": 2, "limit": 2}).json()
    assert last["pages"] == [{"page_number": 3, "text": "Last page"}] and last["next_page"] is None
    row, = all_rows(uploads.factory, Document)
    for secret in (row["storage_key"], str(uploads.root), "parse_run_id"):
        assert secret not in response.text + before.text
    assert response.headers["cache-control"] == "no-store"


def test_real_unicode_line_breaks_nul_normalization_and_unicode_line_separator(parsing):
    document_id = parsing.create(text_pdf([b"A\x80\x81\x82\x83\nB\x84C\x85D"]))
    assert parsing.call(document_id).json()["status"] == "ready"
    text = parsing.call(document_id, method="GET").json()["pages"][0]["text"]
    assert "A\u6c49\u732b\u00e9" in text and "\nB" in text
    assert "\x00" not in text and "\r" not in text
    assert "\u2028" in text


def test_normalization_is_explicit_and_preserves_tabs_unicode_and_line_structure():
    assert normalize_text("e\u0301\r\nA\rB\x00\x01\t\ud800") == "\u00e9\nA\nB\t\ufffd"


def test_wholly_blank_pdf_is_complete_no_text_and_recommends_ocr(parsing):
    document_id = parsing.create(text_pdf([None, None]))
    body = parsing.call(document_id).json()
    assert body["status"] == "ready" and body["page_count"] == 2
    assert body["has_text"] is False and body["text_outcome"] == "no_text"
    assert body["ocr_recommended"] is True and body["error_code"] is None
    assert parsing.call(document_id, method="GET").json()["pages"] == [
        {"page_number": 1, "text": ""}, {"page_number": 2, "text": ""}]


@pytest.mark.parametrize("user,status", [("A",200),("C",200),("D",200),("E",403),("F",404),("B",404),(None,401)])
def test_parse_permission_matrix_uses_real_jwt(parsing, user, status):
    response = parsing.call(parsing.create(), user=user)
    assert response.status_code == status, response.text


@pytest.mark.parametrize("user,status", [("A",200),("C",200),("D",200),("E",200),("F",404),("B",404),(None,401)])
def test_page_read_permission_matrix(parsing, user, status):
    response = parsing.call(parsing.create(), user=user, method="GET")
    assert response.status_code == status


@pytest.mark.parametrize("method", ["POST", "GET"])
def test_cross_workspace_document_and_missing_document_share_inaccessible_contract(parsing, method):
    document_id = parsing.create()
    wrong = parsing.call(document_id, user="B", workspace="B", method=method)
    missing = parsing.call(uuid4(), method=method)
    nonmember = parsing.call(document_id, user="B", method=method)
    assert wrong.status_code == missing.status_code == nonmember.status_code == 404
    assert wrong.json() == missing.json() == nonmember.json() == {"detail": "Workspace not found"}


@pytest.mark.parametrize("params", [{"limit":0},{"limit":21},{"after_page":-1},{"after_page":10001},{"limit":"bad"}])
def test_page_cursor_limits_are_redacted(parsing, params):
    response = parsing.call(parsing.create(), method="GET", params=params)
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid document parse input"}


def test_ready_result_reused_without_running_worker_or_loading_storage_settings(parsing, monkeypatch):
    document_id = parsing.create()
    first = parsing.call(document_id)
    worker = Mock(side_effect=AssertionError("must reuse"))
    monkeypatch.setattr(service, "extract_pdf", worker)
    monkeypatch.setattr(service, "get_upload_settings", worker)
    assert parsing.call(document_id).json() == first.json()
    assert parsing.call(document_id, method="GET").json()["page_count"] == 3
    worker.assert_not_called()


@pytest.mark.parametrize("kind,code", [("pages","page_limit"),("page","page_text_limit"),("total","total_text_limit"),("output","output_limit")])
def test_real_worker_enforces_page_text_and_output_limits_atomically(parsing, uploads, kind, code):
    data = text_pdf([b"hello", b"world"])
    if kind == "output":
        data = text_pdf([b"x" * 1500])
    document_id = parsing.create(data)
    if kind == "pages": parsing.settings.max_pages = 1
    if kind == "page": parsing.settings.max_page_chars = 4
    if kind == "total":
        parsing.settings.max_page_chars = 8
        parsing.settings.max_total_chars = 8
    if kind == "output": parsing.settings.max_output_bytes = 1024
    body = parsing.call(document_id).json()
    assert body["status"] == "failed" and body["error_code"] == code, body
    assert body["page_count"] is None and body["has_text"] is None
    assert all_rows(uploads.factory, DocumentPage) == []
    assert parsing.call(document_id, method="GET").json()["pages"] == []


@pytest.mark.parametrize("fault", ["missing", "changed-bytes"])
def test_missing_or_changed_source_produces_fixed_failure_and_no_pages(parsing, uploads, fault):
    document_id = parsing.create()
    file, = uploads.root.glob("*.pdf")
    if fault == "missing": file.unlink()
    else: file.write_bytes(b"x" * file.stat().st_size)
    response = parsing.call(document_id)
    assert response.status_code == 200 and response.json()["status"] == "failed"
    assert response.json()["error_code"] == ("storage_error" if fault == "missing" else "invalid_pdf")
    assert all_rows(uploads.factory, DocumentPage) == []


def test_failed_and_idle_processing_attempts_can_retry_with_new_run_id(parsing, uploads, monkeypatch):
    document_id = parsing.create()
    extract = service.extract_pdf
    monkeypatch.setattr(service, "extract_pdf", Mock(side_effect=ExtractionFailed("invalid_pdf")))
    assert parsing.call(document_id).json()["status"] == "failed"
    failed, = all_rows(uploads.factory, Document)
    old_token = failed["parse_run_id"]
    with uploads.factory.begin() as session:
        session.execute(update(Document).values(status="processing"))
    monkeypatch.setattr(service, "extract_pdf", extract)
    assert parsing.call(document_id).json()["status"] == "ready"
    ready, = all_rows(uploads.factory, Document)
    assert ready["parse_run_id"] != old_token and len(all_rows(uploads.factory, DocumentPage)) == 3


def test_active_lease_conflicts_cleanup_skips_and_extraction_holds_no_connection(parsing, uploads, monkeypatch):
    document_id = parsing.create()
    entered, release = Event(), Event()
    extract = service.extract_pdf
    def blocked(*args):
        assert uploads.factory.kw["bind"].pool.checkedout() == 0
        entered.set()
        assert release.wait(10)
        return extract(*args)
    monkeypatch.setattr(service, "extract_pdf", blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(parsing.call, document_id)
        try:
            assert entered.wait(10)
            assert parsing.call(document_id).status_code == 409
            current = parsing.call(document_id, method="GET").json()
            assert current["status"] == "processing" and current["pages"] == []
            assert run_maintenance(uploads.settings)["counts"] == {"busy": 1}
        finally:
            release.set()
        assert future.result(timeout=15).json()["status"] == "ready"


@pytest.mark.parametrize("change,status", [("disabled",401),("revoked",404),("viewer",403),("workspace",404)])
def test_final_permission_rechecked_after_real_extraction(parsing, uploads, monkeypatch, change, status):
    document_id = parsing.create()
    extract = service.extract_pdf
    def changed(*args):
        assert uploads.factory.kw["bind"].pool.checkedout() == 0
        result = extract(*args)
        subject = uploads.tenants.users["D"]
        with uploads.factory.begin() as session:
            if change == "disabled": session.execute(update(User).where(User.id==subject).values(is_active=False))
            if change == "revoked": session.execute(delete(WorkspaceMember).where(WorkspaceMember.user_id==subject))
            if change == "viewer": session.execute(update(WorkspaceMember).where(WorkspaceMember.user_id==subject).values(role="viewer"))
            if change == "workspace": session.execute(delete(Workspace).where(Workspace.id==uploads.tenants.spaces["A"]))
        return result
    monkeypatch.setattr(service, "extract_pdf", changed)
    assert parsing.call(document_id, user="D").status_code == status
    assert all_rows(uploads.factory, DocumentPage) == []
    if change == "workspace":
        assert all_rows(uploads.factory, Document) == []
    else:
        assert all_rows(uploads.factory, Document)[0]["status"] == "processing"
        monkeypatch.setattr(service, "extract_pdf", extract)
        assert parsing.call(document_id, user="C").json()["status"] == "ready"


def test_old_attempt_cannot_publish_over_new_run_or_ready_pages(parsing, uploads):
    document_id = parsing.create()
    from uuid import UUID
    did, wid, subject = UUID(document_id), uploads.tenants.spaces["A"], uploads.tenants.users["A"]
    key = all_rows(uploads.factory, Document)[0]["storage_key"]
    with LocalStorage(uploads.settings) as storage:
        with storage.lease(key):
            old, *_ = service.claim_parse(subject, wid, did, key)
            new, *_ = service.claim_parse(subject, wid, did, key)
            with pytest.raises(ParseSuperseded):
                service.publish_parse(subject, wid, did, key, old, ExtractedText(("late",)))
            service.publish_parse(subject, wid, did, key, new, ExtractedText(("current",)))
            with pytest.raises(ParseSuperseded):
                service.publish_parse(subject, wid, did, key, old, error_code="timeout")
    assert parsing.call(document_id, method="GET").json()["pages"] == [{"page_number":1,"text":"current"}]


@pytest.mark.parametrize("phase", ["claim","publish"])
@pytest.mark.parametrize("applied", [False, True])
def test_unknown_commit_preserves_actual_result_and_recovers_under_lease(parsing, uploads, monkeypatch, phase, applied):
    document_id = parsing.create()
    factory = uploads.factory
    def mark(session, *_):
        states = [row.status for row in session.dirty if isinstance(row, Document)]
        if "processing" in states: session.info["parse-phase"] = "claim"
        if "ready" in states: session.info["parse-phase"] = "publish"
    event.listen(factory, "before_flush", mark)
    def after(session):
        if session.info.get("parse-phase") == phase:
            raise RuntimeError("synthetic-private-after-commit")
    commit = factory.class_.commit
    def before(self):
        if self.info.get("parse-phase") == phase:
            raise OperationalError(None,None,RuntimeError("synthetic-private-commit"))
        return commit(self)
    try:
        if applied: event.listen(factory, "after_commit", after)
        else: monkeypatch.setattr(factory.class_, "commit", before)
        response = parsing.call(document_id)
        assert response.status_code == 503, response.text
        assert response.json() == {"detail":"Document parse commit outcome is unknown; read status before retrying"}
    finally:
        event.remove(factory, "before_flush", mark)
        if applied: event.remove(factory, "after_commit", after)
        else: monkeypatch.setattr(factory.class_, "commit", commit)
    pages = all_rows(factory, DocumentPage)
    assert len(pages) == (3 if phase == "publish" and applied else 0)
    assert parsing.call(document_id).json()["status"] == "ready"
    assert len(all_rows(factory, DocumentPage)) == 3


def test_partial_insert_failure_rolls_back_all_pages_then_retry_succeeds(parsing, uploads):
    document_id = parsing.create()
    engine = uploads.factory.kw["bind"]
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TRIGGER reject_page BEFORE INSERT ON document_pages WHEN NEW.page_number=2 BEGIN SELECT RAISE(ABORT,'synthetic-private'); END")
    response = parsing.call(document_id)
    assert response.status_code == 500 and response.json() == {"detail":"Document parsing failed"}
    assert all_rows(uploads.factory, DocumentPage) == []
    assert all_rows(uploads.factory, Document)[0]["status"] == "processing"
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER reject_page")
    assert parsing.call(document_id).json()["status"] == "ready"


def test_workspace_delete_during_parse_never_resurrects_document_or_pages(parsing, uploads, workspace_api, monkeypatch):
    document_id = parsing.create()
    extract = service.extract_pdf
    def deleted(*args):
        result = extract(*args)
        assert workspace_api("DELETE",workspace="A").status_code == 204
        assert run_maintenance(uploads.settings)["counts"] == {"busy":1}
        return result
    monkeypatch.setattr(service, "extract_pdf", deleted)
    assert parsing.call(document_id).status_code == 404
    assert all_rows(uploads.factory, Document) == all_rows(uploads.factory, DocumentPage) == []
    assert len(all_rows(uploads.factory, FileCleanupTask)) == 1
    assert run_maintenance(uploads.settings)["counts"] == {"deleted":1}


@pytest.mark.parametrize("malformed", [b"",b"{}\n",b"{}\n{}\n{}\n",b"x"*1025])
def test_parent_protocol_rejects_incomplete_malformed_or_oversized_output(malformed):
    settings = ParseSettings(max_output_bytes=1024,_env_file=None)
    with pytest.raises(ExtractionFailed):
        decode_output(malformed,settings)



def test_image_only_page_is_preserved_as_no_text(parsing):
    from pypdf.generic import NumberObject
    writer = PdfWriter()
    page = writer.add_blank_page(width=200,height=200)
    image = DecodedStreamObject()
    image.set_data(b"\xff\xff\xff")
    image.update({NameObject("/Type"):NameObject("/XObject"),NameObject("/Subtype"):NameObject("/Image"),
        NameObject("/Width"):NumberObject(1),NameObject("/Height"):NumberObject(1),
        NameObject("/ColorSpace"):NameObject("/DeviceRGB"),NameObject("/BitsPerComponent"):NumberObject(8)})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"):DictionaryObject({NameObject("/Im0"):writer._add_object(image)})})
    content=DecodedStreamObject();content.set_data(b"q 100 0 0 100 10 10 cm /Im0 Do Q")
    page[NameObject("/Contents")] = writer._add_object(content)
    buffer=BytesIO();writer.write(buffer)
    did=parsing.create(buffer.getvalue())
    assert parsing.call(did).json()["text_outcome"]=="no_text"
    assert parsing.call(did,method="GET").json()["pages"]==[{"page_number":1,"text":""}]


def test_viewer_can_read_actual_text_after_ready_and_orm_document_cascade(parsing, uploads):
    from uuid import UUID
    did=parsing.create()
    assert parsing.call(did).json()["status"]=="ready"
    result=parsing.call(did,user="E",method="GET")
    assert result.status_code==200 and result.json()["pages"][0]["text"]=="First page"
    with uploads.factory.begin() as session:
        row=session.get(Document,UUID(did))
        assert len(row.pages)==3
        session.delete(row)
    assert all_rows(uploads.factory,DocumentPage)==[]
    assert parsing.call(did,user="E",method="GET").status_code==404


def test_invalid_jwt_and_initially_disabled_account_never_start_worker(parsing, uploads, auth_client, monkeypatch):
    did=parsing.create()
    worker=Mock(side_effect=AssertionError("Must reject before extraction"))
    monkeypatch.setattr(service,"extract_pdf",worker)
    path="/api/v1/workspaces/"+str(uploads.tenants.spaces["A"])+"/documents/"+did+"/parse"
    response=auth_client.post(path,headers={"Authorization":"Bearer invalid-synthetic-token"})
    assert response.status_code==401 and response.json()=={"detail":"Invalid access token"}
    with uploads.factory.begin() as session:
        session.execute(update(User).where(User.id==uploads.tenants.users["D"]).values(is_active=False))
    assert parsing.call(did,user="D").status_code==401
    worker.assert_not_called()


def test_new_processing_claim_fences_prior_attempt_without_using_age(parsing, uploads):
    did=parsing.create()
    with uploads.factory.begin() as session:
        session.execute(update(Document).values(status="processing",parse_run_id=uuid4(),parse_version=PARSER_VERSION))
    row,=all_rows(uploads.factory,Document)
    with LocalStorage(uploads.settings) as store:
        with store.lease(row["storage_key"]):
            assert parsing.call(did).status_code==409
    assert parsing.call(did).json()["status"]=="ready"


def test_page_protocol_excess_frames_and_noncanonical_text_are_rejected():
    import json
    settings=ParseSettings(_env_file=None)
    header=json.dumps({"parser_version":PARSER_VERSION,"page_count":1})
    trailer=json.dumps({"complete":True,"page_count":1})
    for text in ("bad\x00text","bad\ud800text"):
        data=("\n".join([header,json.dumps({"page_number":1,"text":text}),trailer])+"\n").encode()
        with pytest.raises(ExtractionFailed):decode_output(data,settings)
    with pytest.raises(ExtractionFailed):
        decode_output((header+"\n"+"\n"*(settings.max_pages+20)+trailer+"\n").encode(),settings)



def test_legacy_ready_without_parse_metadata_is_not_reported_as_no_text(parsing, uploads):
    did=parsing.create()
    # Before 0004, ready was a valid metadata status without page storage.
    with uploads.factory.begin() as session:
        session.execute(update(Document).values(status="ready"))
    response=parsing.call(did,method="GET")
    assert response.status_code==503
    assert response.json()=={"detail":"Document parse result is unavailable; retry parsing"}
    parsed=parsing.call(did).json()
    assert parsed["status"]=="ready" and parsed["page_count"]==3
    assert parsed["has_text"] is True and parsed["text_outcome"]=="extracted"
