"""信息表生成：列顺序、状态配色、分组与文件名。"""

from __future__ import annotations

import io
from datetime import date

import pytest
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from fx_certscan.cert_profile import CertColumn, CertProfile, default_profile_set
from fx_certscan.info_report import (
    EXTRA_COLUMNS,
    InfoRow,
    InfoSheetData,
    build_info_workbooks,
    group_rows_by_profile,
    info_file_name,
    row_from_values,
    write_info_workbook,
)
from fx_certscan.sheet_style import CONTENT_ROW_HEIGHT
from fx_certscan.types import CertStatus, Verdict

TODAY = date(2026, 11, 14)


def _row(profile_key: str = "builder", **values: str) -> InfoRow:
    return InfoRow(profile_key=profile_key, values=dict(values))


def _sheet(sheet_data: InfoSheetData) -> tuple[list, list]:
    """读回工作簿，返回 (表头, 第一行数据)。"""
    workbook = load_workbook(io.BytesIO(write_info_workbook(sheet_data, now=TODAY)))
    sheet = workbook.active
    headers = [cell.value for cell in sheet[1]]
    first_row = [cell.value for cell in sheet[2]] if sheet.max_row >= 2 else []
    workbook.close()
    return headers, first_row


class TestFileNaming:
    def test_plain_name(self) -> None:
        assert info_file_name("建造师证") == "建造师证.xlsx"

    def test_with_stamp(self) -> None:
        assert info_file_name("身份证", stamp="20261114_2130") == "身份证_20261114_2130.xlsx"

    def test_illegal_characters_are_replaced(self) -> None:
        """类型名里带 ``/`` 之类会让 Windows 无法落盘。"""
        assert info_file_name("证书/证明") == "证书_证明.xlsx"

    def test_empty_name_falls_back(self) -> None:
        assert info_file_name("") == "证件.xlsx"


class TestWorkbookLayout:
    def test_headers_follow_profile_then_extra_columns(self) -> None:
        """列顺序 = 该类型列 + 四个附加列（状态 / 到期日 / 剩余天数 / 路径）。"""
        profile = default_profile_set().by_key("id_card")
        sheet_data = InfoSheetData(profile=profile, rows=[_row("id_card", name="张三")])

        headers, _row_values = _sheet(sheet_data)

        expected = [column.header for column in profile.columns] + [
            header for header, _width in EXTRA_COLUMNS
        ]
        assert headers == expected

    def test_values_land_in_matching_columns(self) -> None:
        profile = default_profile_set().by_key("id_card")
        sheet_data = InfoSheetData(
            profile=profile,
            rows=[
                InfoRow(
                    profile_key="id_card",
                    values={
                        "name": "张三",
                        "gender": "女",
                        "id_card": "500101199207075335",
                        "birth_date": "1992-07-07",
                        "address": "重庆市渝北区",
                        "valid_from": "2015-01-01",
                        "valid_to": "2035-01-01",
                    },
                )
            ],
        )

        _headers, row_values = _sheet(sheet_data)

        assert row_values[:7] == [
            "张三",
            "女",
            "500101199207075335",
            "1992-07-07",
            "重庆市渝北区",
            "2015-01-01",
            "2035-01-01",
        ]

    def test_missing_field_renders_placeholder(self) -> None:
        """空字段写 ``—``：明确表示「此处没有」，与空白区分开。"""
        profile = default_profile_set().by_key("id_card")
        sheet_data = InfoSheetData(profile=profile, rows=[_row("id_card", name="张三")])

        _headers, row_values = _sheet(sheet_data)

        assert row_values[1] == "—"

    def test_status_cell_uses_status_text(self) -> None:
        profile = default_profile_set().by_key("builder")
        sheet_data = InfoSheetData(
            profile=profile,
            rows=[InfoRow(profile_key="builder", values={"name": "李四"}, status=CertStatus.VALID)],
        )

        _headers, row_values = _sheet(sheet_data)

        status_index = len(profile.columns)
        assert row_values[status_index] == "有效"

    def test_status_cell_is_colored(self) -> None:
        """过期用浅红底，和有效期报告一致。"""
        profile = default_profile_set().by_key("builder")
        sheet_data = InfoSheetData(
            profile=profile,
            rows=[
                InfoRow(
                    profile_key="builder",
                    values={"name": "李四"},
                    status=CertStatus.EXPIRED,
                )
            ],
        )

        workbook = load_workbook(io.BytesIO(write_info_workbook(sheet_data, now=TODAY)))
        sheet = workbook.active
        cell = sheet.cell(row=2, column=len(profile.columns) + 1)
        fill = str(cell.fill.start_color.rgb)
        workbook.close()

        assert "FFE0E0" in fill

    def test_path_column_written(self) -> None:
        profile = default_profile_set().by_key("builder")
        sheet_data = InfoSheetData(
            profile=profile,
            rows=[
                InfoRow(
                    profile_key="builder",
                    values={"name": "李四"},
                    source_path="证件/建造师.png",
                )
            ],
        )

        _headers, row_values = _sheet(sheet_data)

        assert row_values[-1] == "证件/建造师.png"

    def test_workbook_has_no_summary_text(self) -> None:
        """信息表不写「共提取 N 份」这类底部总结，只保留表头和数据。"""
        profile = default_profile_set().by_key("builder")
        sheet_data = InfoSheetData(
            profile=profile,
            rows=[
                InfoRow(profile_key="builder", values={"name": "甲"}, status=CertStatus.VALID),
                InfoRow(profile_key="builder", values={"name": "乙"}, status=CertStatus.EXPIRED),
                InfoRow(profile_key="builder", values={"name": "丙"}, status=CertStatus.EXPIRED),
            ],
        )

        workbook = load_workbook(io.BytesIO(write_info_workbook(sheet_data, now=TODAY)))
        sheet = workbook.active
        joined = " ".join(
            str(cell.value) for row in sheet.iter_rows() for cell in row if cell.value
        )
        assert "共提取" not in joined
        assert sheet.max_row == 4
        assert sheet.row_dimensions[2].height == CONTENT_ROW_HEIGHT
        assert sheet["A2"].border.left.style == "thin"
        workbook.close()

    def test_empty_sheet_is_rejected(self) -> None:
        """没有数据行时不应生成文件（空表只会让人以为漏扫）。"""
        profile = default_profile_set().by_key("builder")
        with pytest.raises(ValueError):
            write_info_workbook(InfoSheetData(profile=profile, rows=[]))

    def test_auto_filter_covers_data(self) -> None:
        profile = default_profile_set().by_key("builder")
        sheet_data = InfoSheetData(profile=profile, rows=[_row("builder", name="甲")])
        workbook = load_workbook(io.BytesIO(write_info_workbook(sheet_data)))
        assert workbook.active.auto_filter.ref is not None
        workbook.close()


class TestGrouping:
    def test_groups_by_profile_key(self) -> None:
        profile_set = default_profile_set()
        rows = [
            _row("builder", name="甲"),
            _row("id_card", name="乙"),
            _row("builder", name="丙"),
        ]

        sheets = group_rows_by_profile(rows, profile_set)

        keys = [sheet.profile.key for sheet in sheets]
        assert keys == ["builder", "id_card"]
        assert [sheet.row_count for sheet in sheets] == [2, 1]

    def test_unknown_key_falls_back_to_generic(self) -> None:
        profile_set = default_profile_set()
        sheets = group_rows_by_profile([_row("不存在的类型", name="甲")], profile_set)

        assert len(sheets) == 1
        assert sheets[0].profile.is_generic is True

    def test_empty_rows_produce_no_sheets(self) -> None:
        assert group_rows_by_profile([], default_profile_set()) == []

    def test_order_follows_profile_order_not_input_order(self) -> None:
        profile_set = default_profile_set()
        rows = [_row("id_card", name="乙"), _row("builder", name="甲")]

        keys = [sheet.profile.key for sheet in group_rows_by_profile(rows, profile_set)]

        assert keys.index("builder") < keys.index("id_card")


class TestBuildWorkbooks:
    def test_only_non_empty_types_are_built(self) -> None:
        profile_set = default_profile_set()
        sheets = group_rows_by_profile([_row("builder", name="甲")], profile_set)

        workbooks = build_info_workbooks(sheets, now=TODAY)

        assert list(workbooks) == ["建造师证.xlsx"]

    def test_each_type_gets_its_own_file(self) -> None:
        profile_set = default_profile_set()
        sheets = group_rows_by_profile(
            [_row("builder", name="甲"), _row("id_card", name="乙")], profile_set
        )

        workbooks = build_info_workbooks(sheets, now=TODAY)

        assert sorted(workbooks) == ["建造师证.xlsx", "身份证.xlsx"]

    def test_bytes_are_readable_workbooks(self) -> None:
        profile_set = default_profile_set()
        sheets = group_rows_by_profile([_row("builder", name="甲")], profile_set)
        workbooks = build_info_workbooks(sheets, now=TODAY)

        workbook = load_workbook(io.BytesIO(workbooks["建造师证.xlsx"]))
        assert workbook.active["A1"].value == "姓名"
        workbook.close()


class TestRowHelpers:
    def test_row_from_values_keeps_fields(self) -> None:
        row = row_from_values({"name": "张三"}, profile_key="id_card", status=CertStatus.VALID)
        assert row.profile_key == "id_card"
        assert row.value_of("name") == "张三"
        assert row.status is CertStatus.VALID

    def test_is_empty_ignores_metadata(self) -> None:
        assert InfoRow(values={}, status=CertStatus.VALID).is_empty() is True
        assert InfoRow(values={"name": ""}).is_empty() is True
        assert InfoRow(values={"name": "张三"}).is_empty() is False

    def test_custom_profile_columns_respected(self) -> None:
        """用户自定义的列也要能出表。"""
        profile = CertProfile(
            key="custom",
            name="自定义证",
            columns=(CertColumn(header="姓名", field_key="name"),),
            is_generic=True,
        )
        sheet_data = InfoSheetData(profile=profile, rows=[_row("custom", name="甲")])

        headers, row_values = _sheet(sheet_data)

        assert headers[0] == "姓名"
        assert row_values[0] == "甲"

    def test_from_verdict_copies_payment_months(self) -> None:
        verdict = Verdict(
            status=CertStatus.NOT_QUALIFIED,
            covered_months="2026-09",
            missing_months="2026-08、2026-10",
        )
        row = InfoRow.from_verdict(
            profile_key="social_insurance",
            values={"name": "王五"},
            verdict=verdict,
            source_path="参保证明.png",
            source_name="参保证明.png",
        )
        assert row.covered_months == "2026-09"
        assert row.missing_months == "2026-08、2026-10"
        assert row.status is CertStatus.NOT_QUALIFIED
        assert row.value_of("name") == "王五"


class TestSocialInsuranceColumns:
    def test_payment_columns_follow_remaining_days(self) -> None:
        """参保证明在剩余天数和路径之间写出缴费月份、缺失月份。"""
        profile = default_profile_set().by_key("social_insurance")
        assert profile is not None
        sheet_data = InfoSheetData(
            profile=profile,
            rows=[
                InfoRow(
                    profile_key="social_insurance",
                    values={"name": "王五", "employer": "某公司"},
                    covered_months="2026-08、2026-09、2026-10",
                    missing_months="无",
                    source_path="证件/参保证明.png",
                )
            ],
        )

        headers, row_values = _sheet(sheet_data)

        path_at = headers.index("工作区内路径")
        assert headers[path_at - 2 : path_at] == ["缴费月份", "缺失月份"]
        assert row_values[headers.index("缴费月份")] == "2026-08、2026-09、2026-10"
        assert row_values[headers.index("缺失月份")] == "无"
        assert row_values[path_at] == "证件/参保证明.png"

    def test_blank_payment_months_use_placeholder(self) -> None:
        profile = default_profile_set().by_key("social_insurance")
        assert profile is not None
        headers, row_values = _sheet(
            InfoSheetData(profile=profile, rows=[_row("social_insurance", name="甲")])
        )
        assert row_values[headers.index("缴费月份")] == "—"
        assert row_values[headers.index("缺失月份")] == "—"

    def test_other_types_do_not_gain_payment_columns(self) -> None:
        profile = default_profile_set().by_key("builder")
        assert profile is not None
        headers, row_values = _sheet(
            InfoSheetData(
                profile=profile,
                rows=[
                    InfoRow(
                        profile_key="builder",
                        values={"name": "甲"},
                        covered_months="2026-08",
                        missing_months="2026-09",
                    )
                ],
            )
        )
        assert "缴费月份" not in headers
        assert "2026-08" not in row_values

    def test_renamed_builtin_and_custom_name_both_qualify(self) -> None:
        renamed = CertProfile(
            key="social_insurance",
            name="社保材料",
            columns=(CertColumn("姓名", "name", 12),),
        )
        custom = CertProfile(
            key="custom_pay",
            name="参保证明",
            columns=(CertColumn("姓名", "name", 12),),
        )
        for profile in (renamed, custom):
            headers, _values = _sheet(
                InfoSheetData(profile=profile, rows=[_row(profile.key, name="甲")])
            )
            assert headers[-3:-1] == ["缴费月份", "缺失月份"]


class TestColumnFit:
    def test_long_text_widens_and_short_text_shrinks(self) -> None:
        profile = default_profile_set().by_key("social_insurance")
        assert profile is not None
        long_months = "、".join(f"2026-{month:02d}" for month in range(1, 13))
        sheet_data = InfoSheetData(
            profile=profile,
            rows=[
                InfoRow(
                    profile_key="social_insurance",
                    values={"name": "甲"},
                    covered_months=long_months,
                )
            ],
        )

        fixed = _width(sheet_data, header="缴费月份", fit_columns=False)
        fitted = _width(sheet_data, header="缴费月份", fit_columns=True)
        name_fixed = _width(sheet_data, header="姓名", fit_columns=False)
        name_fitted = _width(sheet_data, header="姓名", fit_columns=True)

        assert fixed == 36
        assert fitted > fixed
        assert fitted <= 120
        assert name_fixed == 12
        assert name_fitted < name_fixed

    def test_default_fits_columns(self) -> None:
        """不传开关时按内容适应，和设置里的默认勾选一致。"""
        profile = default_profile_set().by_key("id_card")
        assert profile is not None
        sheet_data = InfoSheetData(profile=profile, rows=[_row("id_card", name="甲")])
        assert _width(sheet_data, header="姓名") < 12


class TestConfiguredValidityColumns:
    def test_inspector_period_follows_rule_and_expiry_is_not_duplicated(self) -> None:
        """质检员：有效期限写配置年限，到期日期只保留类型列里的那一列。"""
        profile = default_profile_set().by_key("inspector")
        assert profile is not None
        sheet_data = InfoSheetData(
            profile=profile,
            rows=[
                InfoRow(
                    profile_key="inspector",
                    values={
                        "name": "倩倩",
                        "valid_period": "5年",
                        "valid_to": "2029-10-15",
                        "issue_date": "2024-10-15",
                    },
                    status=CertStatus.VALID,
                    expires_on=date(2027, 10, 15),
                    days_left=336,
                    configured_period="3年",
                    source_path="证件/质检员.png",
                )
            ],
        )

        headers, row_values = _sheet(sheet_data)

        assert headers.count("到期日期") == 1
        assert row_values[headers.index("有效期限")] == "3年"
        assert row_values[headers.index("到期日期")] == "2027-10-15"
        assert "2029-10-15" not in row_values

    def test_printed_period_kept_when_rule_does_not_define_one(self) -> None:
        """没有配置期限时，有效期限仍用证面上抽到的文字。"""
        profile = default_profile_set().by_key("inspector")
        assert profile is not None
        _headers, row_values = _sheet(
            InfoSheetData(
                profile=profile,
                rows=[
                    InfoRow(
                        profile_key="inspector",
                        values={"valid_period": "5年", "valid_to": "2029-10-15"},
                        expires_on=date(2029, 10, 15),
                    )
                ],
            )
        )
        headers = [column.header for column in profile.columns]
        assert row_values[headers.index("有效期限")] == "5年"

    def test_permanent_rule_writes_long_term(self) -> None:
        profile = default_profile_set().by_key("professional_title")
        assert profile is not None
        headers, row_values = _sheet(
            InfoSheetData(
                profile=profile,
                rows=[
                    InfoRow(
                        profile_key="professional_title",
                        values={"valid_period": "2020-2025"},
                        status=CertStatus.PERMANENT,
                        configured_period="长期",
                    )
                ],
            )
        )
        assert row_values[headers.index("有效期限")] == "长期"

    def test_builder_keeps_printed_end_date_beside_judged_expiry(self) -> None:
        """建造师的终止日不是「到期日期」，附加列仍然单独给出判定到期日。"""
        profile = default_profile_set().by_key("builder")
        assert profile is not None
        headers, row_values = _sheet(
            InfoSheetData(
                profile=profile,
                rows=[
                    InfoRow(
                        profile_key="builder",
                        values={"name": "甲", "valid_to": "2029-12-31"},
                        expires_on=date(2028, 1, 1),
                        source_path="证件/建造师.png",
                    )
                ],
            )
        )
        assert headers.count("到期日期") == 1
        assert row_values[headers.index("有效期终止日期")] == "2029-12-31"
        assert row_values[headers.index("到期日期")] == "2028-01-01"

    def test_every_cell_is_centered(self) -> None:
        profile = default_profile_set().by_key("inspector")
        assert profile is not None
        sheet_data = InfoSheetData(
            profile=profile,
            rows=[
                InfoRow(
                    profile_key="inspector",
                    values={"name": "倩倩", "employer": "某公司", "valid_period": "5年"},
                    status=CertStatus.VALID,
                    expires_on=date(2029, 10, 15),
                    days_left=100,
                    source_path="证件/质检员.png",
                )
            ],
        )
        workbook = load_workbook(io.BytesIO(write_info_workbook(sheet_data, now=TODAY)))
        sheet = workbook.active
        for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row, max_col=sheet.max_column):
            for cell in row:
                assert cell.alignment.horizontal == "center"
                assert cell.alignment.vertical == "center"
        workbook.close()


def _width(sheet_data: InfoSheetData, *, header: str, fit_columns: bool = True) -> float:
    workbook = load_workbook(io.BytesIO(write_info_workbook(sheet_data, fit_columns=fit_columns)))
    sheet = workbook.active
    headers = [cell.value for cell in sheet[1]]
    width = sheet.column_dimensions[get_column_letter(headers.index(header) + 1)].width
    workbook.close()
    return float(width)
