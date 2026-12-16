using Titanium.Converter.Core.Models;

namespace Titanium.Converter.Core.Parsing;

/// <summary>Builds what the page shows about a file: kinds, dropdown values, a few rows, lookup sheets.</summary>
public static class Describer
{
    public const int MaxChoices = 50;

    public static FileDescription Describe(SheetData sheet, IReadOnlyList<LookupSheetInfo>? lookups = null)
    {
        var info = new List<ColumnInfo>();
        for (var j = 0; j < sheet.Columns.Count; j++)
        {
            var col = sheet.Rows.Select(r => r[j]).ToList();
            var kind = Values.Kind(col);
            var counts = col.Where(v => !Values.IsBlank(v)).GroupBy(Values.ShowText)
                            .Select(g => (Value: g.Key, Count: g.Count(), First: g.First()))
                            .ToList();
            var ordered = counts.OrderByDescending(c => c.Count).ToList();     // stable: ties keep file order
            var choices = kind == ColumnKind.Text || counts.Count <= MaxChoices
                ? ordered.Take(MaxChoices).Select(c => c.Value).ToList()
                : new List<string>();
            info.Add(new ColumnInfo(sheet.Columns[j], sheet.Units?[j], kind, counts.Count, choices, counts.Count > MaxChoices,
                                    Values.Show(col.FirstOrDefault(v => !Values.IsBlank(v)))));
        }
        var sample = sheet.Rows.Take(5).Select(r => r.Select(Values.Show).ToArray()).ToList();
        return new FileDescription(sheet.SheetNames, sheet.SheetName, info, sheet.Rows.Count, sheet.Units is not null, sample, lookups);
    }

    public static LookupSheetInfo Lookup(SheetData sheet) => new(
        sheet.SheetName, sheet.Columns, sheet.Rows.Count,
        Enumerable.Range(0, sheet.Columns.Count).Select(j => Values.Kind(sheet.Rows.Select(r => r[j]))).ToList());
}
