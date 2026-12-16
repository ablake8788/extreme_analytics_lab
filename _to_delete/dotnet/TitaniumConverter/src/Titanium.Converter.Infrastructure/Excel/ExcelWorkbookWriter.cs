using ClosedXML.Excel;
using Titanium.Converter.Core.Abstractions;
using Titanium.Converter.Core.Models;

namespace Titanium.Converter.Infrastructure.Excel;

/// <summary>Writes the result in the template layout: bold header, units row, rows with date / time formats,
/// then the template's other sheets (e.g. Daily Weather Reference). Saves to a .part file and renames it.</summary>
public sealed class ExcelWorkbookWriter : IWorkbookWriter
{
    public void Write(ConversionResult result, string targetPath, string? templatePath, bool copyOtherSheets)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(targetPath))!);
        using var wb = new XLWorkbook();
        var ws = wb.Worksheets.Add(SheetName(result.Sheet));
        for (var c = 0; c < result.Columns.Count; c++)
        {
            ws.Cell(1, c + 1).Value = result.Columns[c];
            ws.Cell(1, c + 1).Style.Font.Bold = true;
        }
        var firstData = 2;
        if (result.Units is not null)
        {
            for (var c = 0; c < result.Units.Count; c++)
                if (!string.IsNullOrEmpty(result.Units[c])) ws.Cell(2, c + 1).Value = result.Units[c];
            firstData = 3;
        }
        WriteRows(ws, firstData, result.Rows);
        ws.SheetView.FreezeRows(firstData - 1);

        if (copyOtherSheets && templatePath is not null && File.Exists(templatePath))
        {
            using var tpl = new XLWorkbook(templatePath);
            foreach (var other in tpl.Worksheets.Skip(1))
            {
                if (wb.Worksheets.Contains(other.Name)) continue;
                var copy = wb.Worksheets.Add(SheetName(other.Name));
                var lastRow = other.LastRowUsed()?.RowNumber() ?? 0;
                var lastCol = other.LastColumnUsed()?.ColumnNumber() ?? 0;
                var rows = new List<object?[]>();
                for (var r = 1; r <= lastRow; r++)
                    rows.Add(Enumerable.Range(1, lastCol).Select(c => ExcelWorkbookReader.ToValue(other.Cell(r, c))).ToArray());
                if (rows.Count == 0) continue;
                for (var c = 0; c < rows[0].Length; c++)
                {
                    SetCell(copy.Cell(1, c + 1), rows[0][c]);
                    copy.Cell(1, c + 1).Style.Font.Bold = true;
                }
                WriteRows(copy, 2, rows.Skip(1).ToList());
            }
        }

        var part = targetPath + ".part";
        wb.SaveAs(part);
        File.Move(part, targetPath, overwrite: true);
    }

    private static void WriteRows(IXLWorksheet ws, int firstRow, IReadOnlyList<object?[]> rows)
    {
        for (var i = 0; i < rows.Count; i++)
        {
            var row = rows[i];
            for (var c = 0; c < row.Length; c++)
                if (row[c] is not null) SetCell(ws.Cell(firstRow + i, c + 1), row[c]);
        }
    }

    private static void SetCell(IXLCell cell, object? v)
    {
        switch (v)
        {
            case null: return;
            case string s: cell.Value = s; break;
            case double d: cell.Value = d; break;
            case int i: cell.Value = (double)i; break;
            case long l: cell.Value = (double)l; break;
            case bool b: cell.Value = b; break;
            case DateTime dt:
                cell.Value = dt;
                cell.Style.NumberFormat.Format = dt.TimeOfDay == TimeSpan.Zero ? "mm/dd/yyyy" : "mm/dd/yyyy hh:mm:ss";
                break;
            case DateOnly d0:
                cell.Value = d0.ToDateTime(TimeOnly.MinValue);
                cell.Style.NumberFormat.Format = "mm/dd/yyyy";
                break;
            case TimeSpan t:
                cell.Value = t;
                cell.Style.NumberFormat.Format = "hh:mm:ss";
                break;
            default: cell.Value = Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture); break;
        }
    }

    private static string SheetName(string name)
    {
        var bad = new[] { '[', ']', ':', '*', '?', '/', '\\' };
        var n = new string(name.Select(ch => bad.Contains(ch) ? '_' : ch).ToArray()).Trim();
        if (n.Length == 0) n = "Sheet1";
        return n.Length > 31 ? n[..31] : n;
    }
}
