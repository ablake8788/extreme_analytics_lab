using Titanium.Converter.Core.Models;
using Titanium.Converter.Core.Parsing;

namespace Titanium.Converter.Core.Services;

/// <summary>A first mapping: same names; date / time / Unix seconds from a date-time; values per SensorID learnt
/// from the template's own rows; the outside temperature from a daily lookup sheet of the template.</summary>
public static class MappingSuggester
{
    public static Dictionary<string, MappingRule> Suggest(FileDescription src, FileDescription tpl, SheetData templateSheet)
    {
        var sCols = src.Columns.Select(c => c.Name).ToList();
        var byNorm = new Dictionary<string, string>();
        foreach (var c in sCols) byNorm.TryAdd(Values.Norm(c), c);
        var kind = src.Columns.ToDictionary(c => c.Name, c => c.Kind);
        var dtCol = sCols.FirstOrDefault(c => kind[c] == ColumnKind.Datetime && Values.Norm(c) != "date")
                    ?? sCols.FirstOrDefault(c => kind[c] == ColumnKind.Datetime);
        var dateCol = byNorm.GetValueOrDefault("date") ?? dtCol;
        var timeCol = byNorm.GetValueOrDefault("time");
        var tzCol = sCols.FirstOrDefault(c => Values.Norm(c) is "timezone" or "tz");

        var map = new Dictionary<string, MappingRule>();
        foreach (var t in tpl.Columns)
        {
            var n = Values.Norm(t.Name);
            MappingRule rule;
            if (byNorm.TryGetValue(n, out var same)) rule = new() { Mode = RuleModes.Source, Column = same };
            else if (n == "date" && dtCol is not null) rule = new() { Mode = RuleModes.Date, Column = dtCol };
            else if (n == "time" && dtCol is not null) rule = new() { Mode = RuleModes.Time, Column = dtCol };
            else if (n.StartsWith("timestamp") && n.Contains("utc") && dateCol is not null)
                rule = new() { Mode = RuleModes.Epoch, Column = dateCol, TimeColumn = timeCol ?? "", TzColumn = tzCol ?? "",
                               Tz = tzCol is null ? "America/New_York" : "" };
            else if (n == "networkid" && byNorm.TryGetValue("sensorid", out var sid)) rule = new() { Mode = RuleModes.Source, Column = sid };
            else if (t.Choices.Count == 1 && t.Kind == ColumnKind.Text) rule = new() { Mode = RuleModes.Fixed, Value = t.Choices[0] };
            else rule = new() { Mode = RuleModes.Empty };
            map[t.Name] = rule;
        }

        // outside temperature: a template sheet with a day column and a temperature column
        foreach (var t in tpl.Columns)
        {
            if (!Values.Norm(t.Name).Contains("outside") || map[t.Name].Mode != RuleModes.Empty || dateCol is null) continue;
            foreach (var lk in tpl.Lookups ?? Array.Empty<LookupSheetInfo>())
            {
                var kinds = lk.Columns.Select((c, i) => (c, k: lk.Kinds[i])).ToList();
                var key = kinds.FirstOrDefault(x => x.k == ColumnKind.Datetime).c
                          ?? lk.Columns.FirstOrDefault(c => Values.Norm(c) is "date" or "day");
                var temps = kinds.Where(x => x.k == ColumnKind.Number && x.c.Contains("temp", StringComparison.OrdinalIgnoreCase))
                                 .Select(x => x.c).ToList();
                var wantF = (t.Units ?? "").Trim().StartsWith("f", StringComparison.OrdinalIgnoreCase);
                var val = temps.FirstOrDefault(c => (c.Contains("°F", StringComparison.OrdinalIgnoreCase) || c.Contains("(F)", StringComparison.OrdinalIgnoreCase)) == wantF)
                          ?? temps.FirstOrDefault();
                if (key is null || val is null) continue;
                map[t.Name] = new() { Mode = RuleModes.Lookup, Sheet = lk.Sheet, Key = key, Value = val, Match = dateCol, ByDate = true };
                break;
            }
        }

        // values per SensorID that the template itself shows (Address, Sensor location ...)
        var keyTarget = tpl.Columns.FirstOrDefault(c => Values.Norm(c.Name) == "sensorid")?.Name;
        if (keyTarget is not null && byNorm.TryGetValue("sensorid", out var keySource))
        {
            var learnt = LearnPerKey(templateSheet, keyTarget);
            var srcKeys = src.Columns.First(c => c.Name == keySource).Choices;
            foreach (var t in tpl.Columns)
            {
                if (map[t.Name].Mode != RuleModes.Empty || t.Kind != ColumnKind.Text || !learnt.TryGetValue(t.Name, out var vals)) continue;
                map[t.Name] = new()
                {
                    Mode = RuleModes.PerKey, Key = keySource,
                    Values = srcKeys.ToDictionary(k => k, k => (string?)vals.GetValueOrDefault(k.Trim().ToLowerInvariant(), "")),
                };
            }
        }
        return map;
    }

    /// <summary>{template column: {key value (lower case): its most common value}} from the template rows.</summary>
    public static Dictionary<string, Dictionary<string, string>> LearnPerKey(SheetData template, string keyColumn)
    {
        var k = template.IndexOf(keyColumn);
        var result = new Dictionary<string, Dictionary<string, string>>();
        if (k < 0) return result;
        for (var j = 0; j < template.Columns.Count; j++)
        {
            if (j == k) continue;
            var per = new Dictionary<string, Dictionary<string, int>>();
            foreach (var r in template.Rows)
            {
                if (Values.IsBlank(r[k]) || Values.IsBlank(r[j])) continue;
                var key = Values.ShowText(r[k]).Trim().ToLowerInvariant();
                if (!per.TryGetValue(key, out var counts))
                {
                    counts = new Dictionary<string, int>();
                    per[key] = counts;
                }
                var v = Values.ShowText(r[j]);
                counts[v] = counts.GetValueOrDefault(v) + 1;
            }
            if (per.Count > 0)
                result[template.Columns[j]] = per.ToDictionary(p => p.Key, p => p.Value.OrderByDescending(x => x.Value).First().Key);
        }
        return result;
    }
}
