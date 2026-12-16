using Titanium.Converter.Core.Models;
using Titanium.Converter.Core.Parsing;
using Titanium.Converter.Core.Rules;

namespace Titanium.Converter.Core.Services;

/// <summary>Applies one rule per template column to every source row (template method:
/// build the rules, run them row by row, count what was filled).</summary>
public static class ConversionEngine
{
    public static ConversionResult Convert(
        SheetData source, SheetData template, IReadOnlyDictionary<string, MappingRule> mapping,
        Func<string, SheetData> templateSheet, OutsideTable? outside = null, ConvertOptions? options = null)
    {
        options ??= new ConvertOptions();
        var plan = new List<(string Target, IColumnRule Rule)>();
        var stats = new Dictionary<string, ColumnStats>();
        for (var j = 0; j < template.Columns.Count; j++)
        {
            var target = template.Columns[j];
            var kind = Values.Kind(template.Rows.Take(500).Select(r => r[j]));
            mapping.TryGetValue(target, out var rule);
            var built = RuleFactory.Create(target, rule, new RuleContext(source, kind, templateSheet, outside));
            plan.Add((target, built));
            stats[target] = new ColumnStats { Mode = built.Mode };
        }

        var rows = options.Limit is { } n ? source.Rows.Take(n) : source.Rows;
        var output = new List<object?[]>(options.Limit ?? source.Rows.Count);
        foreach (var row in rows)
        {
            var values = new object?[plan.Count];
            for (var i = 0; i < plan.Count; i++)
            {
                var v = plan[i].Rule.ValueFor(row);
                if (v is string s && s.Length == 0) v = null;
                values[i] = v;
                var st = stats[plan[i].Target];
                if (v is null) st.Missing++; else st.Filled++;
            }
            output.Add(values);
        }

        var headers = template.Columns
            .Select(t => options.Headers is not null && options.Headers.TryGetValue(t, out var h) && !string.IsNullOrWhiteSpace(h) ? h : t)
            .ToList();
        List<string?>? units = null;
        if (template.Units is not null || (options.Units?.Values.Any(u => !string.IsNullOrEmpty(u)) ?? false))
        {
            units = template.Columns.Select((t, i) =>
                options.Units is not null && options.Units.TryGetValue(t, out var u) && u is not null
                    ? (u.Length == 0 ? null : u)
                    : template.Units?[i]).ToList();
        }
        return new ConversionResult(template.SheetName, headers, units, output, stats, source.Rows.Count);
    }
}
