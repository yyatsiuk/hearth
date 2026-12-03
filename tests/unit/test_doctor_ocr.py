"""hearth doctor says whether scanned PDF pages can be read, and never fails off macOS."""

from hearth.engine.pdf import ocr as pdf_ocr
from hearth.setup import doctor


def test_doctor_says_what_the_sample_check_read(monkeypatch) -> None:
    monkeypatch.setattr(pdf_ocr, "unavailable", lambda: None)
    monkeypatch.setattr(pdf_ocr, "describe", lambda: "Apple Vision (test)")
    monkeypatch.setattr(pdf_ocr, "sample_check", lambda timeout_s: (pdf_ocr.SAMPLE, 0.4))
    assert doctor._ocr_check().detail == "Apple Vision (test) read a test line in 0.4 s"
    monkeypatch.setattr(pdf_ocr, "sample_check", lambda timeout_s: ("hearth reads", 0.4))
    check = doctor._ocr_check()
    assert not check.passed and check.detail.endswith("misread a test line as 'hearth reads'")
    monkeypatch.setattr(pdf_ocr, "sample_check", lambda timeout_s: (None, 90.0))
    check = doctor._ocr_check()
    assert not check.passed and check.detail.endswith("did not read a test line within 90 s")


def test_doctor_reports_missing_ocr_as_a_failure_only_on_macos(monkeypatch) -> None:
    monkeypatch.setattr(pdf_ocr, "unavailable", lambda: "pyobjc-framework-Vision is not installed")
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    check = doctor._ocr_check()
    assert not check.passed and "not installed" in check.detail
    monkeypatch.setattr(doctor.sys, "platform", "linux")
    assert doctor._ocr_check().passed
