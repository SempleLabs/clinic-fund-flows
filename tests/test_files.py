import pytest

from clinic_fund_flows import db, ledger
from clinic_fund_flows.cli import main
from clinic_fund_flows.config import ConfigError, load_config
from clinic_fund_flows.demo import run_demo
from clinic_fund_flows.errors import ImportFileError, InvalidTransitionError
from clinic_fund_flows.files import export_month, import_month
from clinic_fund_flows.generator import generate

MONTH = "2026-03"


@pytest.fixture
def folder(cfg, tmp_path):
    conn = ledger.create_books(tmp_path / "source.db", cfg, MONTH)
    generate(conn, cfg, MONTH, 42)
    export_month(conn, cfg, MONTH, tmp_path / "files")
    return tmp_path / "files"


def change(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


def test_files_give_the_same_month_as_the_generator(cfg, folder, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert run_demo(cfg, MONTH, 42, tmp_path / "a") == 0
    assert run_demo(cfg, MONTH, 42, tmp_path / "b", folder) == 0
    assert "180 payment lines · 120 bill lines · 301 bank lines" in capsys.readouterr().out

    def rows(name, table):
        order = "entity_id, entry_date, ref, memo" if table == "journal_entries" else "id"
        conn = db.connect(tmp_path / name / "demo.db")
        columns = "entity_id, entry_date, memo, source, ref" if table == "journal_entries" else "*"
        return [tuple(r) for r in conn.execute(f"SELECT {columns} FROM {table} ORDER BY {order}")]

    for table in ("journal_entries", "transfers", "accruals", "reconciliations", "rec_exceptions"):
        assert rows("a", table) == rows("b", table)
    for name in ("statements/2026-03/tx-dallas.md", "reports/2026-03/leadership-report.md"):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()


def test_bank_references_are_optional(cfg, folder, opened):
    change(folder / "bank.csv", ",fl-miami-fe-20260301-rent", ",")
    import_month(opened, cfg, MONTH, folder)
    assert db.one(opened, "SELECT COUNT(*) FROM bank_lines WHERE ref IS NULL") == 1


@pytest.mark.parametrize(
    "file, old, new, message",
    [
        ("payments.csv", "Card,9344.72", "Card,9344.725", "payments.csv line 2: '9344.725' is not an amount"),
        ("payments.csv", "Card,9344.72", "Card,n/a", "is not an amount"),
        ("payments.csv", "Card,9344.72", "Wire,9344.72", "unknown payment type 'Wire'"),
        ("payments.csv", "fl-miami,2026-03-02", "fl-tampa,2026-03-02", "unknown clinic 'fl-tampa'"),
        ("payments.csv", "2026-03-02", "03/02/2026", "is not a date like"),
        ("payments.csv", "2026-03-02", "2026-04-02", "is not in 2026-03"),
        ("payments.csv", "Settlement ID", "ID", "no column named Settlement ID"),
        ("payments.csv", "fl-miami-pc-20260302-ach-settlement", "fl-miami-pc-20260302-card-settlement", "already used"),
        ("payments.csv", "fl-miami-pc-20260302-card-settlement", "", "no reference"),
        ("bills.csv", "6300,13200.00", "4000,13200.00", "unknown expense account '4000'"),
        ("bills.csv", "6300,13200.00", "6300,-13200.00", "must be more than zero"),
        ("bank.csv", "13200.00,,", "13200.00,13200.00,", "needs a debit or a credit"),
        ("bank.csv", "ba-fl-miami-fe,", "ba-unknown,", "unknown bank account"),
    ],
)
def test_one_bad_line_refuses_everything(cfg, folder, opened, file, old, new, message):
    before = db.one(opened, "SELECT COUNT(*) FROM bank_lines")
    change(folder / file, old, new)
    with pytest.raises(ImportFileError, match=message):
        import_month(opened, cfg, MONTH, folder)
    assert db.one(opened, "SELECT COUNT(*) FROM activity") == 0
    assert db.one(opened, "SELECT COUNT(*) FROM bank_lines") == before


def test_a_month_is_loaded_once(cfg, folder, opened):
    import_month(opened, cfg, MONTH, folder)
    with pytest.raises(InvalidTransitionError):
        import_month(opened, cfg, MONTH, folder)


def test_missing_file(cfg, folder, opened):
    (folder / "bank.csv").unlink()
    with pytest.raises(ImportFileError, match="missing file"):
        import_month(opened, cfg, MONTH, folder)


def test_another_bank_layout_is_only_config(config_dir, folder, tmp_path):
    """One signed column, new names, dollar signs and brackets."""
    change(config_dir / "file_formats.yaml", "debit: Debit, credit: Credit, ref: Reference", "amount: Amt, ref: Trace")
    lines = (folder / "bank.csv").read_text().splitlines()
    out = ["Account,Posted Date,Description,Amt,Trace"]
    for line in lines[1:]:
        account, day, text, debit, credit, ref = line.split(",")
        out.append(f"{account},{day},{text},{f'(${debit})' if debit else f'${credit}'},{ref}")
    (folder / "bank.csv").write_text("\n".join(out) + "\n")
    cfg = load_config(config_dir)
    conn = ledger.create_books(tmp_path / "new.db", cfg, MONTH)
    import_month(conn, cfg, MONTH, folder)
    source = db.connect(tmp_path / "source.db")
    query = "SELECT bank_account_id, date, amount_cents, ref FROM bank_lines ORDER BY id"
    assert [tuple(r) for r in conn.execute(query)] == [tuple(r) for r in source.execute(query)]


def test_file_format_must_name_every_column(config_dir):
    change(config_dir / "file_formats.yaml", ", ref: Bill No", "")
    with pytest.raises(ConfigError, match="file_formats.yaml.*columns must be"):
        load_config(config_dir)


def test_import_command_reports_a_bad_file(config_dir, folder, tmp_path, capsys):
    base = ["--config", str(config_dir), "import-files", "--from", str(folder), "--db"]
    assert main([*base, str(tmp_path / "ok.db")]) == 0
    assert "payment    180 lines" in capsys.readouterr().out
    change(folder / "bills.csv", "13200.00", "oops")
    assert main([*base, str(tmp_path / "bad.db")]) == 1
    assert "ImportFileError: bills.csv line 2" in capsys.readouterr().err
