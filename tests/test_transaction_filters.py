import re

import pytest

import test_audit_regression as regression
from test_company_policy import filter_page, harness, policy_base


ROLES = [
    ("admin@example.com", "/admin/riwayat", False),
    ("super@fixture.test", "/superadmin/riwayat", True),
    ("super@fixture.test", "/admin/riwayat", True),
]
DATES = {"start": regression.TODAY, "end": regression.TODAY}


def exported(harness, path, params, file_format):
    response = harness.client.get(path, query_string={**params, "format": file_format})
    return harness.export_rows(response, file_format)


@pytest.mark.parametrize("email,path,is_super", ROLES)
@pytest.mark.parametrize("cycle", list("ABCD"))
def test_monthly_cycle_keeps_history_totals_and_downloads_in_sync(harness, email, path, is_super, cycle):
    harness.query("UPDATE pegawai SET siklus_gaji=? WHERE id=1", (f" {cycle.lower()} ",))
    harness.query("UPDATE transactions SET status='sukses'")
    harness.login(email)
    params = {**DATES, "siklus": f" {cycle.lower()} ", "status": "sukses"}
    response, context = filter_page(harness, path, **params)
    expected = {1, 11} | ({2, 12} if is_super and cycle == "A" else set())
    assert {row["id"] for row in context["rows"]} == expected
    assert context["total_nom"] == 10000 * len(expected)
    assert context["total_admin"] == 15000 * len(expected)
    assert context["siklus"] == cycle
    html = response.get_data(as_text=True)
    assert f'<option value="{cycle}" selected>' in html
    assert f'type="hidden" name="siklus" value="{cycle}"' in html
    for file_format in ("csv", "xlsx"):
        rows = exported(harness, "/admin/export_filtered", params, file_format)
        assert {int(row["ID"]) for row in rows} == expected
        assert {row["Siklus"] for row in rows} == {cycle}
        assert sum(int(row["Admin"]) for row in rows) == context["total_admin"]


@pytest.mark.parametrize("email,path,is_super", ROLES[:2])
def test_weekly_cutoffs_are_separate_from_monthly_in_history_and_custom_exports(harness, email, path, is_super):
    harness.login(email)
    custom_path = "/superadmin/export_range" if is_super else "/admin/export"
    for day, label in enumerate(("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")):
        harness.query("UPDATE clients SET cutoff_mingguan_aktif=1,cutoff_hari=? WHERE id=1", (day,))
        params = {**DATES, "siklus": f"w{day}", "periode": "all"}
        response, context = filter_page(harness, path, **params)
        assert {row["id"] for row in context["rows"]} == {1, 11}
        assert f'<option value="W{day}" selected>' in response.get_data(as_text=True)
        assert f"Cutoff {label} (mingguan)" in response.get_data(as_text=True)
        for file_format in ("csv", "xlsx"):
            for endpoint in ("/admin/export_filtered", custom_path):
                rows = exported(harness, endpoint, params, file_format)
                assert {int(row["ID"]) for row in rows} == {1, 11}
                assert {row["Siklus"] for row in rows} == {f"Cutoff {label} (mingguan)"}
        monthly_params = {**params, "siklus": "A"}
        _, context = filter_page(harness, path, **monthly_params)
        expected = {2, 12} if is_super else set()
        assert {row["id"] for row in context["rows"]} == expected
        rows = exported(harness, custom_path, monthly_params, "xlsx")
        assert {int(row["ID"]) for row in rows} == expected


@pytest.mark.parametrize("email,path,is_super", ROLES[:2])
@pytest.mark.parametrize("file_format", ("csv", "xlsx"))
def test_exports_split_parent_company_and_project_and_apply_project_scope(harness, email, path, is_super, file_format):
    harness.login(email)
    custom_path = "/superadmin/export_range" if is_super else "/admin/export"
    for endpoint in ("/admin/export_filtered", custom_path):
        params = {**DATES, "periode": "all", "company": "  FIXTURE PT ONE ", "project": " project 1 ", "siklus": "A"}
        rows = exported(harness, endpoint, params, file_format)
        assert {int(row["ID"]) for row in rows} == {1, 11}
        assert {row["Perusahaan"] for row in rows} == {"Fixture PT One"}
        assert {row["Projects"] for row in rows} == {"Project 1"}
        assert {row["Siklus"] for row in rows} == {"A"}
        for project in ("Project 2", "Unknown project"):
            assert exported(harness, endpoint, {**params, "project": project}, file_format) == []
        assert exported(harness, endpoint, {**params, "siklus": "D"}, file_format) == []
        if not is_super:
            # A forged company filter cannot expand the administrator's scope.
            rows = exported(harness, endpoint, {**params, "company": "Fixture PT Two"}, file_format)
            assert {int(row["ID"]) for row in rows} == {1, 11}


@pytest.mark.parametrize("email,path,is_super", ROLES[:2])
def test_custom_export_widgets_are_available_on_history_and_dashboard(harness, email, path, is_super):
    harness.login(email)
    for page in (path, "/superadmin/dashboard" if is_super else "/admin/dashboard"):
        response, context = filter_page(harness, page)
        html = response.get_data(as_text=True)
        assert 'id="export-project" name="project" data-filter-project' in html
        assert 'id="export-cycle" name="siklus"' in html
        assert '<option value="A">' in html
        assert 'value="W6"' not in html
        assert 'id="project-filter-catalog"' in html
        expected = {"Project 1", "Project 2"} if is_super else {"Project 1"}
        assert set(context["projects"]) == expected
        assert {project for entry in context["project_filter_catalog"] for project in entry["projects"]} == expected


def test_cycle_filters_preserve_legacy_project_admin_and_unassigned_admin_scope(harness):
    harness.query("UPDATE admins SET company='Project 1' WHERE id=2")
    harness.login()
    _, context = filter_page(harness, "/admin/riwayat", **DATES, siklus="A")
    assert {row["id"] for row in context["rows"]} == {1, 11}
    for endpoint in ("/admin/export", "/admin/export_filtered"):
        rows = exported(harness, endpoint, {**DATES, "periode": "all", "siklus": "A"}, "xlsx")
        assert {int(row["ID"]) for row in rows} == {1, 11}
    harness.login("empty@fixture.test")
    for endpoint in ("/admin/export", "/admin/export_filtered"):
        assert exported(harness, endpoint, {**DATES, "periode": "all", "siklus": "ALL"}, "xlsx") == []


@pytest.mark.parametrize("cycle", (None, "", "all", "unknown", "W7", "W-1", "W02", "A' OR 1=1 --"))
def test_invalid_cycle_filter_defaults_consistently_without_changing_scope(harness, cycle):
    harness.query("UPDATE pegawai SET siklus_gaji=NULL WHERE id=1")
    harness.login()
    params = {**DATES, "siklus": cycle or ""}
    response, context = filter_page(harness, "/admin/riwayat", **params)
    assert context["siklus"] == "ALL"
    assert {row["id"] for row in context["rows"]} == {1, 11}
    assert 'type="hidden" name="siklus" value="ALL"' in response.get_data(as_text=True)
    for file_format in ("csv", "xlsx"):
        rows = exported(harness, "/admin/export_filtered", params, file_format)
        assert {int(row["ID"]) for row in rows} == {1, 11}
        assert {row["Siklus"] for row in rows} == {"A"}
        rows = exported(harness, "/admin/export", {**params, "periode": "all", "siklus": "A"}, file_format)
        assert {int(row["ID"]) for row in rows} == {1, 11}
        assert {row["Siklus"] for row in rows} == {"A"}


def test_company_without_project_exports_blank_project_and_keeps_parent(harness):
    harness.query("UPDATE pegawai SET perusahaan=NULL WHERE id=1")
    harness.login("super@fixture.test")
    params = {**DATES, "periode": "all", "company": "Fixture PT One"}
    for endpoint in ("/admin/export_filtered", "/admin/export", "/superadmin/export_range"):
        for file_format in ("csv", "xlsx"):
            rows = exported(harness, endpoint, params, file_format)
            assert {int(row["ID"]) for row in rows} == {1, 11}
            assert {row["Perusahaan"] for row in rows} == {"Fixture PT One"}
            assert all(not row["Projects"] for row in rows)


def select_values(html, element_id):
    select = html.split(f'id="{element_id}"', 1)[1].split('</select>', 1)[0]
    return re.findall(r'<option value="([^"]*)"', select)


@pytest.mark.parametrize("email,path,is_super", ROLES[:2])
def test_cycle_dropdown_only_offers_schemes_used_within_admin_scope(harness, email, path, is_super):
    harness.query("UPDATE clients SET cutoff_mingguan_aktif=1,cutoff_hari=2 WHERE id=1")
    harness.query("UPDATE pegawai SET siklus_gaji='D' WHERE id=2")
    harness.login(email)
    dashboard = "/superadmin/dashboard" if is_super else "/admin/dashboard"
    for page in (path, dashboard):
        response, _ = filter_page(harness, page)
        html = response.get_data(as_text=True)
        expected = ["ALL", "D", "W2"] if is_super else ["ALL", "W2"]
        assert select_values(html, "export-cycle") == expected
        if page == path:
            assert select_values(html, "history-cycle") == expected
        assert "Cutoff Minggu" not in html
    # An existing Sunday cutoff is visible only to admins allowed to see it.
    harness.query("UPDATE clients SET cutoff_mingguan_aktif=1,cutoff_hari=6 WHERE id=2")
    response, _ = filter_page(harness, path)
    expected = ["ALL", "W2", "W6"] if is_super else ["ALL", "W2"]
    assert select_values(response.get_data(as_text=True), "history-cycle") == expected


def test_unassigned_admin_has_no_cycle_dropdown_choices_beyond_all(harness):
    harness.login("empty@fixture.test")
    response, _ = filter_page(harness, "/admin/riwayat")
    html = response.get_data(as_text=True)
    assert select_values(html, "history-cycle") == ["ALL"]
    assert select_values(html, "export-cycle") == ["ALL"]


def test_obsolete_cycle_link_does_not_add_an_unused_cutoff_to_dropdown(harness):
    harness.login()
    response, context = filter_page(harness, "/admin/riwayat", **DATES, siklus="W6")
    html = response.get_data(as_text=True)
    assert select_values(html, "history-cycle") == ["ALL", "", "A"]
    assert "Cutoff Minggu" not in html
    assert 'selected disabled>Pilihan tidak tersedia</option>' in html
    assert context["rows"] == []
    rows = exported(harness, "/admin/export_filtered", {**DATES, "siklus": "W6"}, "xlsx")
    assert rows == []
