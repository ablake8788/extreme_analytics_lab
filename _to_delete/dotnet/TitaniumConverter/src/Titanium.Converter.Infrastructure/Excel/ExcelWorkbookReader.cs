using ClosedXML.Excel;
using Titanium.Converter.Core.Abstractions;
using Titanium.Converter.Core.Models;

namespace Titanium.Converter.Infrastructure.Excel;

/// <summary>Reads .xlsx / .xlsm with ClosedXML. Values: string, double, bool, DateTime, TimeSpan (time of day).</summary>
public sealed class ExcelWorkbookReader : IWorkbookReader
{
    public bool CanRead(string path) =>
        path.EndsWith(".xlsx", StringComparison.OrdinalIgnoreCase) || path.EndsWith(".xlsm", StringComparison.OrdinalIgnoreCase);

    public RawSheet Read(string path, string? sheet = null)
    {
        try
        {
            using var wb = new XLWorkbook(path);
            var names = wb.Worksheets.Select(w => w.Name).ToList();
            var ws = sheet is not null && wb.TryGetWorksheet(sheet, out var named) ? named : wb.Worksheet(1);
            var lastRow = ws.LastRowUsed()?.RowNumber() ?? 0;
            var lastCol = ws.LastColumnUsed()?.ColumnNumber() ?? 0;
            var rows = new List<object?[]>(Math.Max(lastRow, 0));
            for (var r = 1; r <= lastRow; r++)
            {
                var row = ws.Row(r);
                var values = new object?[lastCol];
                var any = false;
                for (var c = 1; c <= lastCol; c++)
                {
                    values[c - 1] = ToValue(row.Cell(c));
                    any |= values[c - 1] is not null;
                }
                if (any) rows.Add(values);
            }
            return new RawSheet(ws.Name, names, rows);
        }
        catch (Exception ex) when (ex is not ConvertException)
        {
            throw new ConvertException($"Could not read the file: {ex.Message}");
        }
    }

    internal static object? ToValue(IXLCell cell)
    {
        var v = cell.Value;
        switch (v.Type)
        {
            case XLDataType.Blank: return null;
            case XLDataType.Text:
                var s = v.GetText();
                return string.IsNullOrWhiteSpace(s) ? null : s;
            case XLDataType.Number: return v.GetNumber();
            case XLDataType.Boolean: return v.GetBoolean();
            case XLDataType.TimeSpan:
                var t = v.GetTimeSpan();
                return t.Days == 0 ? t : t - TimeSpan.FromDays(t.Days);
            case XLDataType.DateTime:
                var d = v.GetDateTime();
                return d.Date <= new DateTime(1900, 1, 1) && d.TimeOfDay != TimeSpan.Zero ? d.TimeOfDay : d;   // a time stored as 1899-12-30 hh:mm
            case XLDataType.Error: return null;
            default: return cell.GetFormattedString();
        }
    }
}
