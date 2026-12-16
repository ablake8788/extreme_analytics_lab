using ClosedXML.Excel;
using Titanium.Converter.Core.Models;

namespace Titanium.Converter.Tests;

/// <summary>A small source export (2 sensors, 3 days, 2 readings a day) and a template like
/// La-Z-Boy_JB_Outside_Temperature_template.xlsx (14 columns, units row, Daily Weather Reference sheet).</summary>
public static class TestData
{
    public static readonly string[] Ids = { "0D67DB89-EC85-4B9B-86D5-25CD90B05CB3", "FFEF4075-E09F-48A4-B901-7A6A73CCA62B" };

    public static readonly string[] SourceColumns =
        { "Site", "SensorCategory", "SensorID", "Date", "Time", "Timezone", "Timestamp (UTC)", "Day/Night", "AHU 1 (channel 0)" };

    public static readonly string[] TemplateColumns =
    {
        "Customer", "Site", "Address", "Network Id", "SensorCategory", "Sensor location", "SensorID", "Date", "Time",
        "Timezone", "Timestamp (UTC)", "Day/Night", "AHU 1 (channel 0)", "Outside Temperature ",
    };

    public static SheetData Source()
    {
        var rows = new List<object?[]>();
        for (var k = 0; k < Ids.Length; k++)
            for (var d = 0; d < 3; d++)
                foreach (var h in new[] { 9, 21 })
                    rows.Add(new object?[]
                    {
                        "La-Z-Boy Jensen Beach", "AHU1 temperature", Ids[k], new DateTime(2026, 5, 25 + d), new TimeSpan(h, 14, 29),
                        "America/New_York", 1779714869d + d * 86400 + (h - 9) * 3600, h == 9 ? "Day" : "Night", 72.5 + k + d,
                    });
        return new SheetData("Sheet1", new[] { "Sheet1" }, SourceColumns,
            new string?[] { null, null, null, "MM/DD/YYYY", "hh:mm:ss", null, "seconds", null, "Fahrenheit" }, rows);
    }

    public static SheetData Template()
    {
        var rows = Ids.Select((id, i) => new object?[]
        {
            "La-Z-Boy", "La-Z-Boy Jensen Beach", "4360 NW Federal Highway", id, "AHU1 temperature",
            i == 0 ? "1st Floor Lobby (channel 0)" : "2nd floor office (channel 0)", id, new DateTime(2026, 5, 25),
            new TimeSpan(11, 14, 29), "America/New_York", 1779722069d, "Day", 73.7, 83.5,
        }).ToList();
        return new SheetData("Sheet1", new[] { "Sheet1", "Daily Weather Reference" }, TemplateColumns,
            new string?[] { null, null, null, null, null, null, null, "MM/DD/YYYY", "hh:mm:ss", null, "seconds", null, "Fahrenheit", "Fahrenheit" },
            rows);
    }

    public static SheetData Weather() => new("Daily Weather Reference", new[] { "Sheet1", "Daily Weather Reference" },
        new[] { "Date", "Historical daily temperature (°C)", "Daily temperature (°F)", "Matched transactions" },
        null,
        new List<object?[]>
        {
            new object?[] { new DateTime(2026, 5, 25), 28.6, 83.5, 10d },
            new object?[] { new DateTime(2026, 5, 26), 28.9, 84.0, 10d },
            new object?[] { new DateTime(2026, 5, 27), 27.5, 81.5, 10d },
            new object?[] { "Source: city-level weather, not an on-site sensor.", null, null, null },
        });

    /// <summary>Writes a sheet (header, units row, rows) - and optional extra sheets - as .xlsx.</summary>
    public static string WriteXlsx(string path, SheetData main, params SheetData[] others)
    {
        using var wb = new XLWorkbook();
        foreach (var s in new[] { main }.Concat(others))
        {
            var ws = wb.Worksheets.Add(s.SheetName);
            var r = 1;
            for (var c = 0; c < s.Columns.Count; c++) ws.Cell(r, c + 1).Value = s.Columns[c];
            if (s.Units is not null)
            {
                r++;
                for (var c = 0; c < s.Units.Count; c++) if (s.Units[c] is { } u) ws.Cell(r, c + 1).Value = u;
            }
            foreach (var row in s.Rows)
            {
                r++;
                for (var c = 0; c < row.Length; c++)
                {
                    var cell = ws.Cell(r, c + 1);
                    switch (row[c])
                    {
                        case string t: cell.Value = t; break;
                        case double x: cell.Value = x; break;
                        case DateTime dt: cell.Value = dt; cell.Style.NumberFormat.Format = "mm/dd/yyyy"; break;
                        case TimeSpan ts: cell.Value = ts; cell.Style.NumberFormat.Format = "hh:mm:ss"; break;
                    }
                }
            }
        }
        wb.SaveAs(path);
        return path;
    }

    public static string TempDir()
    {
        var d = Path.Combine(Path.GetTempPath(), "ticonv-" + Guid.NewGuid().ToString("N")[..8]);
        Directory.CreateDirectory(d);
        return d;
    }
}
