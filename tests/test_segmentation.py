"""Segmentation rules, the segmented dataset, the fake segmenter, and their durable forms."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from netrias_client import TabularDataset, TabularFormat, dataset_from_rows, read_tabular
from netrias_client._tabular import column_index_from_key
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from src.domain.cde import CDEInfo, CdeType
from src.domain.cde_catalog import CdeCatalog
from src.domain.columns import ColumnKey, column_key_from_string
from src.domain.data_model_version_reference import DataModelVersionReference
from src.domain.manifest import ColumnMappingManifest
from src.domain.segmentation import (
    DerivedColumn,
    InvalidSegmentationError,
    InvalidSegmentationResultError,
    SegmentationExample,
    SegmentationResult,
    SegmentationRule,
    SegmentationSpec,
    SegmentLetter,
    SegmentPart,
    build_segmented_dataset,
    derived_column_from_key,
    distinct_source_values,
    require_no_derived_choices,
    require_valid_segmentations,
    review_context_dataset,
)
from src.domain.workflow_state import ConfirmedMappingChoices, WorkflowState, WorkflowStateSchemaError
from src.integrations.fake_segmenter import FakeSegmenter
from src.persistence.segmented_dataset_store import read_segmented_dataset, write_segmented_dataset
from src.persistence.segmented_tabular import write_segmented_tabular
from src.settings import ConfigurationError, RuntimeProfile, _validate_segmentation

_FILE_ID = "abcdef0123456789abcdef0123456789"
_SOURCE = column_key_from_string("col_0001")
_A, _B, _C = SegmentLetter.A, SegmentLetter.B, SegmentLetter.C


def _parts(count: int) -> tuple[SegmentPart, ...]:
    letters = tuple(SegmentLetter)
    return tuple(SegmentPart(letters[index], f"cde_{index}", f"Part {index}") for index in range(count))


def _spec(examples: tuple[SegmentationExample, ...] = ()) -> SegmentationSpec:
    return SegmentationSpec(
        _SOURCE,
        (SegmentPart(_A, "tumor_stage", "Stage"), SegmentPart(_B, "staging_system", "System")),
        examples,
    )


def _dataset(rows: list[list[str]]) -> TabularDataset:
    return dataset_from_rows(headers=["id", "stage", "site"], rows=rows, source_format=TabularFormat.CSV)


def _rule(error: pytest.ExceptionInfo[InvalidSegmentationError]) -> SegmentationRule:
    return error.value.rule


@pytest.mark.parametrize(
    ("source", "parts", "examples", "rule"),
    [
        ("col_0001", _parts(1), (), SegmentationRule.PART_COUNT),
        ("col_0001", _parts(6) + (SegmentPart(SegmentLetter.F, "cde_x", "X"),), (), SegmentationRule.PART_COUNT),
        ("col_0001", (SegmentPart(_B, "a", "A"), SegmentPart(_A, "b", "B")), (), SegmentationRule.PART_LETTERS),
        ("col_0001", (SegmentPart(_A, "a", "A"), SegmentPart(_C, "b", "B")), (), SegmentationRule.PART_LETTERS),
        ("col_0001", (SegmentPart(_A, "same", "A"), SegmentPart(_B, "same", "B")), (), SegmentationRule.REPEATED_CDE),
        ("col_0001", (SegmentPart(_A, "a", "A"), SegmentPart(_B, "b", " ")), (), SegmentationRule.BLANK_OUTPUT_NAME),
        ("col_0001", (SegmentPart(_A, "a", "A"), SegmentPart(_B, "b", " B")), (), SegmentationRule.BLANK_OUTPUT_NAME),
        ("col_0001", (SegmentPart(_A, "a", "A"), SegmentPart(_B, "b", "A")), (), SegmentationRule.REPEATED_OUTPUT_NAME),
        ("col_0001~a", _parts(2), (), SegmentationRule.DERIVED_SOURCE),
        ("col_0001", _parts(2), (SegmentationExample("x", {_C: "y"}),), SegmentationRule.UNKNOWN_EXAMPLE_LETTER),
    ],
    ids=["one-part", "seven-parts", "out-of-order", "gap", "repeated-cde", "blank-name", "untrimmed-name",
         "repeated-name", "derived-source",
         "unknown-example-letter"],
)
def test_spec_rejects_each_broken_rule_with_a_typed_error(
    source: str, parts: tuple[SegmentPart, ...], examples: tuple[SegmentationExample, ...], rule: SegmentationRule,
) -> None:
    # Given a segmentation that breaks one rule
    source_key = column_key_from_string(source)

    # When it is built
    with pytest.raises(InvalidSegmentationError) as error:
        SegmentationSpec(source_key, parts, examples)

    # Then the error names that rule
    assert _rule(error) is rule


def test_two_and_six_parts_are_the_inclusive_limits() -> None:
    # Given the smallest and largest allowed part lists
    # When each spec is built
    specs = [SegmentationSpec(_SOURCE, _parts(count)) for count in (2, 6)]

    # Then both are accepted with their derived keys in part order
    assert [str(spec.derived_column(spec.parts[-1]).key) for spec in specs] == ["col_0001~b", "col_0001~f"]


def test_reference_rules_reject_pass_through_cdes_and_unknown_columns() -> None:
    # Given a model with one PV CDE and one pass-through CDE
    catalog = CdeCatalog.from_cdes([
        CDEInfo(None, "tumor_stage", "Tumor stage", CdeType.PV),
        CDEInfo(None, "free_text", "Free text", CdeType.PASSTHROUGH),
    ])
    pass_through = SegmentationSpec(
        _SOURCE, (SegmentPart(_A, "tumor_stage", "Stage"), SegmentPart(_B, "free_text", "Note")),
    )
    valid = SegmentationSpec(
        _SOURCE, (SegmentPart(_A, "tumor_stage", "Stage"), SegmentPart(_B, "tumor_stage_2", "Other")),
    )

    # When each is checked against the upload columns
    with pytest.raises(InvalidSegmentationError) as not_pv:
        require_valid_segmentations({_SOURCE: pass_through}, [_SOURCE], catalog)
    with pytest.raises(InvalidSegmentationError) as unknown_cde:
        require_valid_segmentations({_SOURCE: valid}, [_SOURCE], catalog)
    with pytest.raises(InvalidSegmentationError) as unknown_column:
        require_valid_segmentations({_SOURCE: pass_through}, [column_key_from_string("col_0000")], catalog)

    # Then each names the broken rule
    assert [_rule(not_pv), _rule(unknown_cde), _rule(unknown_column)] == [
        SegmentationRule.NOT_PV_CDE, SegmentationRule.NOT_PV_CDE, SegmentationRule.UNKNOWN_SOURCE_COLUMN,
    ]


def test_mapping_choices_cannot_name_a_derived_column() -> None:
    # Given a source key and a derived key
    # When each is checked as a mapping-choice key
    require_no_derived_choices([_SOURCE])
    with pytest.raises(InvalidSegmentationError) as error:
        require_no_derived_choices([column_key_from_string("col_0001~a")])

    # Then only the derived key is rejected
    assert _rule(error) is SegmentationRule.DERIVED_COLUMN_CHOICE


def test_derived_key_names_its_source_and_is_never_a_source_position() -> None:
    # Given a derived column
    derived = DerivedColumn(_SOURCE, _B)

    # When its key is read back
    parsed = derived_column_from_key(derived.key)

    # Then it round-trips, and no position can be parsed from it
    assert str(derived.key) == "col_0001~b"
    assert parsed == derived
    assert column_index_from_key(str(derived.key)) is None
    assert [derived_column_from_key(column_key_from_string(key)) for key in ("col_0001", "col_0001~B", "~a")] == [
        None, None, None,
    ]


def test_segmented_dataset_replaces_the_source_in_place_and_keeps_values_exact() -> None:
    # Given a source column between two others, with a missing part and a missing cell
    dataset = _dataset([["1", "IIIA (AJCC 8)", "Lung"], ["2", "IV", "Breast"], ["3", "", "Heart"]])
    result = SegmentationResult({
        "IIIA (AJCC 8)": {_A: " IIIA", _B: "AJCC 8 "},
        "IV": {_A: "IV"},
    })

    # When the segmented dataset is built
    segmented = build_segmented_dataset(dataset, {_SOURCE: _spec()}, {_SOURCE: result})

    # Then the derived columns sit where the source was, in part order, with values untouched
    assert [(column.key, column.index, column.header) for column in segmented.columns] == [
        ("col_0000", 0, "id"), ("col_0001~a", 1, "Stage"), ("col_0001~b", 2, "System"), ("col_0002", 3, "site"),
    ]
    assert segmented.rows == [
        ["1", " IIIA", "AJCC 8 ", "Lung"], ["2", "IV", "", "Breast"], ["3", "", "", "Heart"],
    ]


def test_segmented_dataset_rejects_a_result_that_does_not_fit() -> None:
    # Given results that miss a value, name an unknown part, or are absent
    dataset = _dataset([["1", "IV", "Lung"]])
    missing_value = SegmentationResult({})
    unknown_part = SegmentationResult({"IV": {_C: "x"}})

    # When each is used to build the segmented dataset
    # Then each is a segmentation failure
    for results in ({_SOURCE: missing_value}, {_SOURCE: unknown_part}, {}):
        with pytest.raises(InvalidSegmentationResultError):
            build_segmented_dataset(dataset, {_SOURCE: _spec()}, results)


_cell_text = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=6)


@given(
    rows=st.lists(st.lists(_cell_text, min_size=3, max_size=3), max_size=8),
    pieces=st.lists(_cell_text, min_size=0, max_size=3),
)
def test_segmented_dataset_is_deterministic_and_keeps_unsegmented_columns(
    rows: list[list[str]], pieces: list[str],
) -> None:
    # Given any dataset and a segmenter result that gives each value the same parts
    dataset = _dataset(rows)
    letters = (_A, _B)
    result = SegmentationResult({
        value: dict(zip(letters, pieces, strict=False)) for value in distinct_source_values(dataset, _SOURCE)
    })

    # When the segmented dataset is built twice
    first = build_segmented_dataset(dataset, {_SOURCE: _spec()}, {_SOURCE: result})
    second = build_segmented_dataset(dataset, {_SOURCE: _spec()}, {_SOURCE: result})

    # Then both builds match, other columns are unchanged, and every derived cell is a returned part or empty
    assert first == second
    assert [[row[0], row[3]] for row in first.rows] == [[row[0], row[2]] for row in rows]
    allowed = {*pieces, ""}
    assert all(row[1] in allowed and row[2] in allowed for row in first.rows)


def test_fake_segmenter_prefers_examples_and_otherwise_splits_on_separators() -> None:
    # Given a spec with one example
    spec = _spec((SegmentationExample("Stage IIIA", {_A: "IIIA"}),))

    # When the fake segments example and non-example values
    result = asyncio.run(FakeSegmenter().segment(spec, ("Stage IIIA", "IIIA (AJCC 8)", "IV; AJCC 7; extra", "IV")))

    # Then the example wins, and other values split into parts in order
    assert {value: dict(parts) for value, parts in result.parts_by_value.items()} == {
        "Stage IIIA": {_A: "IIIA"},
        "IIIA (AJCC 8)": {_A: "IIIA", _B: "AJCC 8"},
        "IV; AJCC 7; extra": {_A: "IV", _B: "AJCC 7"},
        "IV": {_A: "IV"},
    }


def test_row_context_shows_the_source_value_before_its_parts() -> None:
    # Given an original and its segmented dataset
    original = _dataset([["1", "IIIA (AJCC 8)", "Lung"]])
    segmented = build_segmented_dataset(
        original, {_SOURCE: _spec()}, {_SOURCE: SegmentationResult({"IIIA (AJCC 8)": {_A: "IIIA", _B: "AJCC 8"}})},
    )

    # When the row context dataset is built
    context = review_context_dataset(original, segmented, {_SOURCE: _spec()})

    # Then the source column precedes its derived columns
    assert [(column.key, column.header) for column in context.columns] == [
        ("col_0000", "id"), ("col_0001", "stage"), ("col_0001~a", "Stage"), ("col_0001~b", "System"),
        ("col_0002", "site"),
    ]
    assert context.rows == [["1", "IIIA (AJCC 8)", "IIIA", "AJCC 8", "Lung"]]


def test_segmented_dataset_artifact_round_trips_keys_headers_and_exact_values(tmp_path: Path) -> None:
    # Given a segmented dataset with padded and empty values in a worksheet
    dataset = TabularDataset(
        columns=build_segmented_dataset(
            _dataset([["1", "a", " x "]]), {_SOURCE: _spec()}, {_SOURCE: SegmentationResult({"a": {_A: " a "}})},
        ).columns,
        rows=[["1", " a ", "", " x "]],
        source_format=TabularFormat.XLSX,
        sheet_name="Sheet 2",
    )
    path = tmp_path / "segmented.parquet"

    # When it is written and read back
    write_segmented_dataset(path, dataset)
    restored = read_segmented_dataset(path)

    # Then every key, header, value, format, and sheet survives
    assert restored == dataset


def _state(choices: ConfirmedMappingChoices) -> WorkflowState:
    return WorkflowState.from_data_model_version(
        _FILE_ID, DataModelVersionReference("model", "1"), ColumnMappingManifest.empty(),
    ).with_mapping_choices(choices)


def test_workflow_state_v4_round_trips_segmentations() -> None:
    # Given confirmed choices with one segmentation and one example
    spec = _spec((SegmentationExample("IIIA (AJCC 8)", {_A: "IIIA", _B: "AJCC 8"}),))
    state = _state(ConfirmedMappingChoices.from_raw({}, {}, {_SOURCE: spec}))

    # When it is stored and loaded
    stored = state.to_store()
    loaded = WorkflowState.from_store(stored, _FILE_ID)

    # Then schema 4 holds the same segmentation
    assert stored["schema_version"] == 4
    assert loaded == state


# Written by the release before segmentation (PR 1 head 6540e0ef). Keep it literal:
# it is the contract that lets that release read plans saved by this one.
_V3_GOLDEN: dict[str, object] = {
    "column_renames": {"col_0000": "Dx"},
    "data_model_key": "model",
    "external_version_number": "1",
    "file_id": _FILE_ID,
    "manual_overrides": {"col_0000": "diagnosis", "col_0001": None},
    "mapping_manifest": {"column_mappings": {}},
    "schema_version": 3,
    "selected_sheet": None,
}


def test_workflow_state_v3_golden_loads_and_saves_byte_for_byte() -> None:
    # Given a schema 3 record exactly as the release before segmentation wrote it
    # When it is loaded and saved again
    loaded = WorkflowState.from_store(_V3_GOLDEN, _FILE_ID)
    saved = loaded.to_store()

    # Then it has no segmentations and saves as the same schema 3 record
    assert loaded.mapping_choices is not None
    assert dict(loaded.mapping_choices.segmentations) == {}
    assert dict(loaded.mapping_choices.column_overrides.to_strings()) == {"col_0000": "diagnosis", "col_0001": None}
    assert saved == _V3_GOLDEN


def test_workflow_state_drops_back_to_v3_when_segmentations_are_removed() -> None:
    # Given a schema 4 plan whose segmentations are then removed
    segmented = _state(ConfirmedMappingChoices.from_raw({}, {}, {_SOURCE: _spec()}))
    plain = _state(ConfirmedMappingChoices.from_raw({}, {}, {}))

    # When each is stored
    # Then only the plan with segmentations uses schema 4
    assert segmented.to_store()["schema_version"] == 4
    assert plain.to_store()["schema_version"] == 3
    assert "segmentations" not in plain.to_store()


def _v4_payload(segmentations: object) -> dict[str, object]:
    return {**_V3_GOLDEN, "schema_version": 4, "segmentations": segmentations}


@pytest.mark.parametrize(
    "segmentations",
    [{"col_0001": {"parts": [{"letter": "A", "cde_key": "a", "output_name": "A"}], "examples": []}}, [], {}],
    ids=["breaks-a-rule", "not-an-object", "empty"],
)
def test_workflow_state_rejects_invalid_stored_segmentations(segmentations: object) -> None:
    # Given a schema 4 record with invalid or empty segmentations
    stored = _v4_payload(segmentations)

    # When it is loaded
    # Then it is a schema error
    with pytest.raises(WorkflowStateSchemaError, match="segmentations"):
        WorkflowState.from_store(stored, _FILE_ID)


def test_workflow_state_v3_cannot_carry_segmentations() -> None:
    # Given a schema 3 record that has a segmentations field
    stored = {**_state(ConfirmedMappingChoices.from_raw({}, {}, {_SOURCE: _spec()})).to_store(), "schema_version": 3}

    # When it is loaded
    # Then it is a schema error
    with pytest.raises(WorkflowStateSchemaError, match="schema 3"):
        WorkflowState.from_store(stored, _FILE_ID)


def test_effective_choices_skip_the_source_and_add_each_derived_column() -> None:
    # Given a manual override on the source column and a segmentation of it
    choices = ConfirmedMappingChoices.from_raw({"col_0001": "diagnosis"}, {"col_0000": "ID"}, {_SOURCE: _spec()})

    # When the effective choices are read
    overrides = dict(choices.effective_overrides().overrides)
    renames = dict(choices.effective_renames().renames)

    # Then the source is skipped and the derived columns carry their part's CDE and name
    derived_a, derived_b = ColumnKey("col_0001~a"), ColumnKey("col_0001~b")
    assert overrides == {_SOURCE: None, derived_a: "tumor_stage", derived_b: "staging_system"}
    assert renames == {ColumnKey("col_0000"): "ID", derived_a: "Stage", derived_b: "System"}


@pytest.mark.parametrize(
    ("flag", "profile", "dev_mode"),
    [
        ("true", RuntimeProfile.PORTABLE, "false"),
        ("true", RuntimeProfile.HOSTED, "true"),
        ("false", RuntimeProfile.HOSTED, "false"),
    ],
    ids=["portable", "hosted-dev-mode", "flag-off"],
)
def test_segmentation_flag_is_accepted_where_the_fake_segmenter_is_safe(
    monkeypatch: pytest.MonkeyPatch, flag: str, profile: RuntimeProfile, dev_mode: str,
) -> None:
    # Given the flag, profile, and DEV_MODE
    monkeypatch.setenv("DATA_CHORD_SEGMENTATION_ENABLED", flag)
    monkeypatch.setenv("DEV_MODE", dev_mode)

    # When settings are validated
    # Then they are accepted
    _validate_segmentation(profile)


@pytest.mark.parametrize(("flag", "match"), [("true", "portable profile or DEV_MODE"), ("yes", "true or false")])
def test_segmentation_flag_is_rejected_in_hosted_without_dev_mode(
    monkeypatch: pytest.MonkeyPatch, flag: str, match: str,
) -> None:
    # Given the hosted profile without DEV_MODE, and an enabled or malformed flag
    monkeypatch.setenv("DATA_CHORD_SEGMENTATION_ENABLED", flag)
    monkeypatch.setenv("DEV_MODE", "false")

    # When settings are validated
    # Then startup fails with the violated rule
    with pytest.raises(ConfigurationError, match=match):
        _validate_segmentation(RuntimeProfile.HOSTED)


def test_segmented_workbook_shifts_only_references_into_the_segmented_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a sheet with a space in its name whose column B is segmented, and formulas on it and another sheet
    upload = tmp_path / "upload.xlsx"
    workbook = Workbook()
    patients = workbook.active
    assert patients is not None
    patients.title = "My Patients"
    patients.append(["id", "stage", "score", "f"])
    patients.append([
        1, "IIIA (AJCC 8)", 3,
        "=SUM(C:C)+SUM(1:1)+TAX+C2+'My Patients'!C2+Other!C2+Table1[x]+SUM(C2:'My Patients'!D2)",
    ])
    other = workbook.create_sheet("Other")
    other.append([
        "=C1+'My Patients'!$C$1:D2+'My Patients'!A1+SUM('My Patients'!C1:'my patients'!D2)",
        "=SUM('My Patients'!$C:'My Patients'!$D)+'[other.xlsx]My Patients'!C2",
    ])
    other["XFD10000"] = "sparse note"
    workbook.save(upload)
    original = read_tabular(upload, sheet_name="My Patients")
    spec = _spec()
    segmented = build_segmented_dataset(
        original, {_SOURCE: spec}, {_SOURCE: SegmentationResult({"IIIA (AJCC 8)": {_A: "IIIA", _B: "AJCC 8"}})},
    )

    # When the segmented copy is written, reading only populated cells
    output = tmp_path / "segmented.xlsx"

    def reject_rectangular_scan(_sheet: Worksheet, min_col: int | None = None) -> None:
        pytest.fail(f"Segmentation scanned a worksheet rectangle starting at column {min_col}.")

    with monkeypatch.context() as patch:
        patch.setattr(type(other), "iter_rows", reject_rectangular_scan)
        patch.setattr(type(other), "iter_cols", reject_rectangular_scan)
        write_segmented_tabular(output, upload, original, segmented, {_SOURCE: spec})

    # Then cells move right of the derived columns, and only references into that sheet's moved columns change
    written = load_workbook(output)
    assert [list(row) for row in written["My Patients"].iter_rows(values_only=True)] == [
        ["id", "Stage", "System", "score", "f"],
        [1, "IIIA", "AJCC 8", 3,
         "=SUM(D:D)+SUM(1:1)+TAX+D2+'My Patients'!D2+Other!C2+Table1[x]+SUM(D2:'My Patients'!E2)"],
    ]
    assert written["Other"]["A1"].value == (
        "=C1+'My Patients'!$D$1:E2+'My Patients'!A1+SUM('My Patients'!D1:'my patients'!E2)"
    )
    assert written["Other"]["B1"].value == "=SUM('My Patients'!$D:'My Patients'!$E)+'[other.xlsx]My Patients'!C2"
    assert written["Other"]["XFD10000"].value == "sparse note"
    assert written.calculation.fullCalcOnLoad is True


def test_segmented_text_copy_is_the_segmented_dataset(tmp_path: Path) -> None:
    # Given a CSV dataset with a segmented column
    original = _dataset([["1", "IIIA (AJCC 8)", "Lung"]])
    segmented = build_segmented_dataset(
        original, {_SOURCE: _spec()}, {_SOURCE: SegmentationResult({"IIIA (AJCC 8)": {_A: "IIIA", _B: "AJCC 8"}})},
    )

    # When the segmented copy is written
    output = tmp_path / "segmented.csv"
    write_segmented_tabular(output, tmp_path / "unused.csv", original, segmented, {_SOURCE: _spec()})

    # Then it holds the segmented dataset as text, like any CSV output
    assert output.read_text() == "id,Stage,System,site\n1,IIIA,AJCC 8,Lung\n"
