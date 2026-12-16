using Titanium.Converter.Core.Models;
using Titanium.Converter.Core.Parsing;

namespace Titanium.Converter.Core.Rules;

/// <summary>Factory: builds the strategy for a template column from the rule the page sent,
/// checking every column name it refers to (messages the user can act on).</summary>
public static class RuleFactory
{
    public static IColumnRule Create(string target, MappingRule? rule, RuleContext ctx)
    {
        rule ??= new MappingRule();
        var mode = string.IsNullOrWhiteSpace(rule.Mode) ? RuleModes.Empty : rule.Mode;
        if (!RuleModes.All.Contains(mode)) throw new ConvertException($"Unknown rule '{mode}' for column '{target}'.");

        int Col(string? name)
        {
            if (string.IsNullOrWhiteSpace(name)) throw new ConvertException($"'{target}': choose a source column.");
            var i = ctx.Source.IndexOf(name);
            if (i < 0) throw new ConvertException($"The source file has no column '{name}'.");
            return i;
        }
        int? Optional(string? name) => string.IsNullOrWhiteSpace(name) ? null : Col(name);

        switch (mode)
        {
            case RuleModes.Source:
                return new SourceColumnRule(Col(rule.Column));
            case RuleModes.Fixed:
                return new FixedValueRule(Values.Typed(rule.Value, ctx.TargetKind));
            case RuleModes.PerKey:
            {
                var values = new Dictionary<string, object?>();
                foreach (var (k, v) in rule.Values ?? new())
                    values[k.Trim().ToLowerInvariant()] = Values.Typed(v, ctx.TargetKind);
                return new PerKeyRule(Col(rule.Key), values);
            }
            case RuleModes.Lookup:
                return new LookupRule(Col(rule.Match), rule.ByDate, LookupTable(target, rule, ctx));
            case RuleModes.DbOutside:
                if (ctx.Outside is null)
                    throw new ConvertException($"'{target}': the outside temperature from the database was not loaded.");
                if (string.IsNullOrWhiteSpace(rule.SiteColumn) && string.IsNullOrWhiteSpace(rule.Site))
                    throw new ConvertException($"'{target}': choose the site column or type the site.");
                return new DbOutsideRule(Col(rule.DateColumn), Optional(rule.TimeColumn), Optional(rule.SiteColumn),
                                         rule.Site, ctx.Outside);
            case RuleModes.Date:
                return new DatePartRule(Col(rule.Column));
            case RuleModes.Time:
                return new TimePartRule(Col(rule.Column));
            case RuleModes.Epoch:
                if (string.IsNullOrWhiteSpace(rule.TzColumn) && string.IsNullOrWhiteSpace(rule.Tz))
                    throw new ConvertException($"'{target}': choose the time zone column or type a time zone (e.g. America/New_York).");
                if (!string.IsNullOrWhiteSpace(rule.Tz) && Values.Zone(rule.Tz) is null)
                    throw new ConvertException($"'{target}': unknown time zone '{rule.Tz}' (use a name like America/New_York).");
                return new EpochRule(Col(rule.Column), Optional(rule.TimeColumn), Optional(rule.TzColumn), rule.Tz);
            default:
                return new EmptyRule();
        }
    }

    private static Dictionary<object, object?> LookupTable(string target, MappingRule rule, RuleContext ctx)
    {
        if (string.IsNullOrWhiteSpace(rule.Sheet)) throw new ConvertException($"'{target}': choose the lookup sheet.");
        var sheet = ctx.TemplateSheet(rule.Sheet);
        var k = sheet.IndexOf(rule.Key ?? "");
        var v = sheet.IndexOf(rule.Value ?? "");
        if (k < 0 || v < 0)
            throw new ConvertException($"Lookup sheet '{rule.Sheet}' has no column '{rule.Key}' or '{rule.Value}'.");
        var table = new Dictionary<object, object?>();
        foreach (var row in sheet.Rows)
            if (Values.MatchKey(row[k], rule.ByDate) is { } key) table.TryAdd(key, row[v]);
        return table;
    }
}
