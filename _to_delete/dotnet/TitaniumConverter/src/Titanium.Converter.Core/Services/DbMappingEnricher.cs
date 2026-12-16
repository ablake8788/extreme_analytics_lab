using Titanium.Converter.Core.Models;
using Titanium.Converter.Core.Parsing;

namespace Titanium.Converter.Core.Services;

/// <summary>Decorates a suggested mapping with what the history database knows. Template values win;
/// the database fills what is still blank.</summary>
public static class DbMappingEnricher
{
    /// <summary>Template column (normalised) -> database field.</summary>
    public static readonly IReadOnlyDictionary<string, string> Fields = new Dictionary<string, string>
    {
        ["site"] = "SiteName", ["sitename"] = "SiteName", ["timezone"] = "Timezone", ["tz"] = "Timezone",
        ["customer"] = "Customer", ["customername"] = "Customer", ["address"] = "Address",
        ["sensorlocation"] = "SensorLocation", ["location"] = "SensorLocation", ["networkid"] = "NetworkId",
        ["sensorcategory"] = "SensorCategory", ["sensorid"] = "SensorExternalId",
    };

    public static readonly IReadOnlyList<string> DetailFields =
        new[] { "SiteName", "Timezone", "Customer", "Address", "SensorLocation", "NetworkId", "SensorCategory" };

    public static string? FieldFor(string column) => Fields.GetValueOrDefault(Values.Norm(column));

    public static void FillPerSensor(Dictionary<string, MappingRule> map, FileDescription src, FileDescription tpl, DbReference db)
    {
        if (!db.Available || db.BySensor.Count == 0) return;
        var keyCol = src.Columns.FirstOrDefault(c => Values.Norm(c.Name) == "sensorid");
        if (keyCol is null || !keyCol.Choices.Any(k => db.BySensor.ContainsKey(k.Trim().ToLowerInvariant()))) return;
        foreach (var t in tpl.Columns)
        {
            var field = FieldFor(t.Name);
            if (field is null || !DetailFields.Contains(field)) continue;
            var rule = map.TryGetValue(t.Name, out var r) ? r : new MappingRule();
            var isOwn = rule.Mode == RuleModes.PerKey && rule.Key == keyCol.Name;
            if (rule.Mode != RuleModes.Empty && !isOwn) continue;
            var values = isOwn && rule.Values is not null ? new Dictionary<string, string?>(rule.Values) : new Dictionary<string, string?>();
            foreach (var k in keyCol.Choices)
            {
                if (!string.IsNullOrWhiteSpace(values.GetValueOrDefault(k))) continue;
                values[k] = db.BySensor.TryGetValue(k.Trim().ToLowerInvariant(), out var d) ? d.GetValueOrDefault(field, "") : "";
            }
            if (values.Values.Any(v => !string.IsNullOrWhiteSpace(v)))
                map[t.Name] = new MappingRule { Mode = RuleModes.PerKey, Key = keyCol.Name, Values = values, FromDb = true };
        }
    }

    /// <summary>The database's outside temperature when the template has no lookup sheet for it.</summary>
    public static void SuggestOutside(Dictionary<string, MappingRule> map, FileDescription src, FileDescription tpl, DbReference db)
    {
        if (!db.Available || db.Outside.Count == 0) return;
        var cols = src.Columns.ToDictionary(c => c.Name);
        var dateCol = cols.Keys.FirstOrDefault(c => Values.Norm(c) == "date")
                      ?? cols.Values.FirstOrDefault(c => c.Kind == ColumnKind.Datetime)?.Name;
        if (dateCol is null) return;
        var timeCol = cols.Keys.FirstOrDefault(c => Values.Norm(c) == "time");
        var siteCol = cols.Keys.FirstOrDefault(c => Values.Norm(c) is "site" or "sitename");
        var dbSites = db.Outside.Select(o => o.Site.Trim().ToLowerInvariant()).ToHashSet();
        if (siteCol is not null && !cols[siteCol].Choices.Any(v => dbSites.Contains(v.Trim().ToLowerInvariant()))) return;
        foreach (var t in tpl.Columns)
        {
            if (!Values.Norm(t.Name).Contains("outside")) continue;
            if (map.TryGetValue(t.Name, out var r) && r.Mode != RuleModes.Empty) continue;
            map[t.Name] = new MappingRule
            {
                Mode = RuleModes.DbOutside, SiteColumn = siteCol ?? "", Site = siteCol is null ? db.Outside[0].Site : "",
                DateColumn = dateCol, TimeColumn = timeCol ?? "",
            };
        }
    }
}
