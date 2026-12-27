import csv
import json

import numpy as np
import pytest

from voxelqc.group_table import GroupTable


def write_table(path, header, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as source:
        writer = csv.writer(source, delimiter="\t" if path.suffix.lower() == ".tsv" else ",")
        writer.writerow(header)
        writer.writerows(rows)
    return GroupTable(path)


@pytest.mark.parametrize("extension", ["csv", "TSV"])
def test_original_values_and_column_roles(tmp_path, extension):
    header = ["specimenID", "anonymous", "reconstruction", "elapsed time", "usable", "thumbnail", "empty"]
    rows = [["003", "004", "early, staged", " -3e-2 ", "0", "a/image.PNG", ""],
            ["017", "007", "later\nversion", "25", "1", "", ""],
            ["003", "010", "early, staged", "NA", "1", "archived/image.jpg", ""]]
    table = write_table(tmp_path / f"example.{extension}", header, rows)
    assert table.fields == header
    assert table.rows == [dict(zip(header, row)) for row in rows]
    assert [s["kind"] for s in table.schema] == [
        "identifier", "identifier", "category", "metric", "category", "path", "category"]
    assert table.numeric_fields == ["specimenID", "anonymous", "elapsed time", "usable"]


def test_invalid_headers_and_width(tmp_path):
    path = tmp_path / "invalid.csv"
    for text in ["a,   \n", "a,a\n", "a,b\n1\n", "a,b\n1,2,3\n"]:
        path.write_text(text)
        with pytest.raises(ValueError):
            GroupTable(path)


def test_legacy_configured_tab_delimited_table(tmp_path):
    path = tmp_path / "measures.txt"
    path.write_text("sample key\tmeasurement\n001\t3.2\n")
    table = GroupTable(path)
    assert table.rows == [{"sample key": "001", "measurement": "3.2"}]
    assert table.numeric_fields == ["sample key", "measurement"]


def test_free_text_failure_in_one_row_keeps_other_rows_usable(tmp_path):
    table = write_table(tmp_path / "partial.csv", ["image", "measure"],
                        [["review.png", "26"], ["not acquired", "scan failed"], ["", "27"]])
    assert table.schema[0]["kind"] == "path"
    assert "measure" in table.numeric_fields


def test_index_can_be_a_continuous_measure_or_integer_position(tmp_path):
    table = write_table(tmp_path / "indices.csv", ["thermal_index", "runIndex", "sample_id", "motion_index"],
                        [[1.75, 1, "1.1", "5.0"], [.25, 2, "1.2", "6"]])
    assert [field["kind"] for field in table.schema] == ["metric", "identifier", "identifier", "metric"]
    fallback = write_table(tmp_path / "fallback.csv", ["local_index", "score"], [[1, 1.25], [2, 1.5]])
    assert [field["kind"] for field in fallback.schema] == ["identifier", "metric"]


def test_pca_matches_standardized_covariance_and_tracks_original_rows(tmp_path):
    header = ["intensity", "motion", "contrast", "constant", "absent"]
    rows = [[4, 7, 11, 2, ""], [1, "NA", 0, 2, ""], [-1, 1, 0, 2, ""],
            [2, 2, 8, "", ""], [0, 9, 3, 2, ""], ["inf", 6, 8, 2, ""], [2, 0, 1, 2, ""]]
    table = write_table(tmp_path / "qc.csv", header, rows)
    result = table.pca(header)
    json.dumps(result, allow_nan=False)
    assert result["dropped"] == ["constant", "absent"]
    assert result["excluded"] == 2
    valid = [0, 2, 3, 4, 6]
    assert [p["row"] for p in result["points"]] == valid
    expected = np.array([rows[i][:3] for i in valid], dtype=float)
    expected = (expected - expected.mean(axis=0)) / expected.std(axis=0, ddof=1)
    eigenvalues, eigenvectors = np.linalg.eigh(np.cov(expected.T))
    top = eigenvectors[:, ::-1][:, :2]
    top *= np.sign(top[np.argmax(abs(top), axis=0), np.arange(2)])
    assert [p["column"] for p in result["loadings"]] == header[:3]
    np.testing.assert_allclose([[p["x"], p["y"]] for p in result["loadings"]], top)
    np.testing.assert_allclose([[p["x"], p["y"]] for p in result["points"]], expected @ top)
    np.testing.assert_allclose(result["variance"], 100 * eigenvalues[::-1][:2] / eigenvalues.sum())
    assert sum(result["variance"]) < 100


def test_pca_reports_columns_that_become_constant_after_row_screening(tmp_path):
    fields = ["a", "b", "c", "globally_constant"]
    rows = [[1, 2, 1, 7], [2, 1, 1, 7], [3, 5, 1, 7], [4, 3, "", ""],
            [5, 8, "", 7], [6, 2, "", 7], ["", 1, 2, 7]]
    table = write_table(tmp_path / "screening.csv", fields, rows)
    result = table.pca(fields)
    assert result["dropped"] == ["globally_constant", "c"]
    assert result["dropped_after_screening"] == ["c"]
    assert result["excluded"] == 4
    assert [point["row"] for point in result["points"]] == [0, 1, 2]

    without_c = table.pca(["a", "b", "globally_constant"])
    assert without_c["dropped_after_screening"] == []
    assert without_c["excluded"] == 1


def test_pca_is_invariant_to_scale_and_handles_subnormals(tmp_path):
    values = [[-2, 4], [0, 1], [1, 3], [2, 0], [-1, -2]]
    fields = ["one", "two"]
    reference = write_table(tmp_path / "normal.csv", fields, values).pca(fields)
    tiny = np.nextafter(0.0, 1)
    extreme = write_table(tmp_path / "extreme.csv", fields,
                          [[a * 8e307, b * tiny] for a, b in values]).pca(fields)
    np.testing.assert_allclose(extreme["variance"], reference["variance"])
    np.testing.assert_allclose([[p["x"], p["y"]] for p in extreme["points"]],
                               [[p["x"], p["y"]] for p in reference["points"]])
    milliseconds = write_table(tmp_path / "rescaled.csv", fields, [[a, b * 0.001] for a, b in values]).pca(fields)
    np.testing.assert_allclose([[p["x"], p["y"]] for p in milliseconds["points"]],
                               [[p["x"], p["y"]] for p in reference["points"]])
    np.testing.assert_allclose([[p["x"], p["y"]] for p in milliseconds["loadings"]],
                               [[p["x"], p["y"]] for p in reference["loadings"]])


@pytest.mark.parametrize(("headers", "rows", "columns", "reason"), [
    (["a", "b"], [], ["a", "b"], "varying"),
    (["a", "b"], [], ["a", "c"], "unknown"),
    (["a", "b"], [], ["a", "a"], "distinct"),
    (["a", "b"], [], "ab", "Choose"),
    (["a", "b"], [[0, 1], [1, 2], ["", 2]], ["a", "b"], "three complete rows"),
    (["a", "b"], [[0, 1], [1, 2], [4, 5]], ["a", "b"], "one independent component"),
    (["a", "b"], [[1, 1], [1, 2], [1, 3], [2, ""]], ["a", "b"], "vary across"),
])
def test_pca_unusable_selection(tmp_path, headers, rows, columns, reason):
    table = write_table(tmp_path / "edge.csv", headers, rows)
    with pytest.raises(ValueError, match=reason):
        table.pca(columns)


def test_numeric_looking_decimal_commas_are_reported_without_rewriting_data(tmp_path):
    table = write_table(tmp_path / "measurements.tsv", ["subject", "decimal commas", "decimal points", "region"],
                        [["001", "0,25", "0.25", "NA"], ["002", "0,75", "0.75", "None"]])
    assert table.comma_decimal_fields == ["decimal commas"]
    assert table.numeric_fields == ["subject", "decimal points"]
    assert table.rows[0]["decimal commas"] == "0,25"


@pytest.mark.parametrize("padding", ["\ufeff", "\u0085", "\x1c", "\u00a0\ufeff\u0085"])
def test_pca_parses_padded_metric_cells_without_rewriting_them(tmp_path, padding):
    values = [["P01","0.12","43"], ["P02","0.14","42"], ["P03","0.19","44"],
              ["P04","0.11","46"], ["P05","0.13","43"], ["P06","0.32","45"], ["P07","1.7","8"]]
    expected = write_table(tmp_path / "plain.csv", ["subject","FD","SNR"], values).pca(["FD","SNR"])
    values[-1][1] = padding + "1.7" + padding
    table = write_table(tmp_path / "padded.csv", ["subject","FD","SNR"], values)
    assert table.rows[-1]["FD"] == values[-1][1]
    assert table.pca(["FD","SNR"]) == expected
    assert table.schema[1]["kind"] == "metric"
