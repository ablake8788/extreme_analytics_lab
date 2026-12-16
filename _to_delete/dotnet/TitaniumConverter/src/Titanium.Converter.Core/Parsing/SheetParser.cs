using Titanium.Converter.Core.Models;

namespace Titanium.Converter.Core.Parsing;

/// <summary>Turns raw rows into columns + optional units row + data (same rules as the Python app's data_loader).</summary>
public static class SheetParser
{
    public static SheetData Parse(RawSheet raw)
    {
        var rows = raw.Rows.Where(r => r.Any(v => !Values.IsBlank(v))).ToList();
        if (rows.Count == 0) throw new ConvertException("The sheet is empty.");
        var header = rows[0];
        var keep = Enumerable.Range(0, header.Length).Where(j => !Values.IsBlank(header[j])).ToList();
        if (keep.Count == 0) throw new ConvertException("The first row has no column names.");

        var seen = new Dictionary<string, int>();
        var columns = new List<string>();
        foreach (var j in keep)
        {
            var name = header[j] is string s ? s : Values.ShowText(header[j]).Trim();
            seen[name] = seen.TryGetValue(name, out var n) ? n + 1 : 1;
            columns.Add(seen[name] == 1 ? name : $"{name} ({seen[name]})");
        }

        var body = rows.Skip(1).ToList();
        List<string?>? units = null;
        if (body.Count > 0 && IsUnitsRow(body[0], body.Skip(1).Take(50).ToList()))
        {
            units = keep.Select(j => j < body[0].Length ? body[0][j] as string : null).ToList();
            body.RemoveAt(0);
        }
        var data = body.Select(r => keep.Select(j => j < r.Length ? r[j] : null).ToArray())
                       .Where(r => r.Any(v => !Values.IsBlank(v)))
                       .ToList();
        return new SheetData(raw.SheetName, raw.SheetNames, columns, units, data);
    }

    /// <summary>Row 2 of an export: 'MM/DD/YYYY', 'hh:mm:ss', 'seconds', 'Fahrenheit' over number / date columns.
    /// A unit over a column that has no values yet does not count against it.</summary>
    internal static bool IsUnitsRow(object?[] row, IReadOnlyList<object?[]> below)
    {
        var filled = row.Where(v => !Values.IsBlank(v)).ToList();
        if (filled.Count == 0 || !filled.All(v => v is string s && s.Length <= 40)) return false;
        var overData = false;
        for (var j = 0; j < row.Length; j++)
        {
            if (Values.IsBlank(row[j])) continue;
            var col = below.Select(r => j < r.Length ? r[j] : null).Where(v => !Values.IsBlank(v)).Take(20).ToList();
            if (col.Count == 0) continue;
            if (col.All(v => v is double or DateTime or TimeSpan)) overData = true;
        }
        return overData;
    }
}
