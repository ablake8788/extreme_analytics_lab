using Titanium.Converter.Core.Abstractions;
using Titanium.Converter.Core.Models;
using Titanium.Converter.Core.Parsing;

namespace Titanium.Converter.Core.Services;

/// <summary>Facade for the File converter: reading, describing, suggesting, converting, writing and
/// storing - one object the web layer (or a desktop / console front end) calls.</summary>
public sealed class ConverterService(IEnumerable<IWorkbookReader> readers, IWorkbookWriter writer, IHistoryRepository history)
{
    private readonly IReadOnlyList<IWorkbookReader> _readers = readers.ToList();

    public SheetData Read(string path, string? sheet = null)
    {
        var reader = _readers.FirstOrDefault(r => r.CanRead(path))
                     ?? throw new ConvertException("Only .xlsx, .xlsm and .csv files can be converted.");
        return SheetParser.Parse(reader.Read(path, sheet));
    }

    public FileDescription Describe(string path, string? sheet = null, bool withLookups = false)
    {
        var data = Read(path, sheet);
        List<LookupSheetInfo>? lookups = null;
        if (withLookups)
        {
            lookups = new List<LookupSheetInfo>();
            foreach (var other in data.SheetNames.Where(n => n != data.SheetName))
            {
                try { lookups.Add(Describer.Lookup(Read(path, other))); }
                catch (ConvertException) { /* an empty sheet is no lookup */ }
            }
        }
        return Describer.Describe(data, lookups);
    }

    public async Task<(Dictionary<string, MappingRule> Mapping, DbReference Db)> SuggestAsync(
        string sourcePath, string? sourceSheet, string templatePath, string? templateSheet, CancellationToken ct = default)
    {
        var src = Describe(sourcePath, sourceSheet);
        var tpl = Describe(templatePath, templateSheet, withLookups: true);
        var map = MappingSuggester.Suggest(src, tpl, Read(templatePath, templateSheet));
        var db = await ReferenceAsync(ct);
        DbMappingEnricher.FillPerSensor(map, src, tpl, db);
        DbMappingEnricher.SuggestOutside(map, src, tpl, db);
        return (map, db);
    }

    public async Task<DbReference> ReferenceAsync(CancellationToken ct = default)
    {
        if (!history.Enabled) return DbReference.Unavailable("The history database is switched off (History:Enabled = false).");
        try { return await history.GetReferenceAsync(ct); }
        catch (DbUnavailableException ex) { return DbReference.Unavailable(ex.Message); }
    }

    public async Task<ConversionResult> ConvertAsync(
        string sourcePath, string? sourceSheet, string templatePath, string? templateSheet,
        IReadOnlyDictionary<string, MappingRule> mapping, ConvertOptions? options = null, CancellationToken ct = default)
    {
        var source = Read(sourcePath, sourceSheet);
        var template = Read(templatePath, templateSheet);
        OutsideTable? outside = null;
        var dbRules = mapping.Values.Where(r => r.Mode == RuleModes.DbOutside).ToList();
        if (dbRules.Count > 0)
        {
            if (!history.Enabled) throw new ConvertException("The outside temperature from the database needs the history database (History:Enabled).");
            var sites = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var r in dbRules)
            {
                if (!string.IsNullOrWhiteSpace(r.SiteColumn))
                {
                    var j = source.IndexOf(r.SiteColumn);
                    if (j < 0) throw new ConvertException($"The source file has no column '{r.SiteColumn}'.");
                    foreach (var row in source.Rows)
                        if (!Values.IsBlank(row[j])) sites.Add(Values.ShowText(row[j]).Trim());
                }
                else if (!string.IsNullOrWhiteSpace(r.Site)) sites.Add(r.Site.Trim());
            }
            try { outside = await history.GetOutsideAsync(sites, ct); }
            catch (DbUnavailableException ex) { throw new ConvertException(ex.Message); }
        }
        return ConversionEngine.Convert(source, template, mapping, name => Read(templatePath, name), outside, options);
    }

    public void Write(ConversionResult result, string targetPath, string templatePath, bool copyOtherSheets) =>
        writer.Write(result, targetPath, templatePath, copyOtherSheets);

    /// <summary>The columns of a converted file that can be analysed (numbers; not times, not the outside temperature).</summary>
    public static IReadOnlyList<string> ValueColumns(SheetData converted)
    {
        var skip = new[] { "timestamp", "epoch", "datetime", "date", "time" };
        var result = new List<string>();
        for (var j = 0; j < converted.Columns.Count; j++)
        {
            var n = Values.Norm(converted.Columns[j]);
            if (skip.Any(s => n.StartsWith(s, StringComparison.Ordinal)) || n.Contains("outside")) continue;
            if (Values.Kind(converted.Rows.Select(r => r[j])) == ColumnKind.Number) result.Add(converted.Columns[j]);
        }
        return result;
    }

    public async Task<SaveToDbResult> SaveToDbAsync(string path, string fileName, string? valueColumn, CancellationToken ct = default)
    {
        if (!history.Enabled) throw new DbUnavailableException("The history database is switched off (History:Enabled = false).");
        var converted = Read(path);
        if (ValueColumns(converted).Count == 0) throw new ConvertException("The converted file has no value column to store.");
        return await history.SaveConvertedAsync(path, fileName, converted, valueColumn, ct);
    }
}
