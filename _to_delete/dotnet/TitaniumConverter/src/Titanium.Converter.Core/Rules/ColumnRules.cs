using Titanium.Converter.Core.Models;
using Titanium.Converter.Core.Parsing;

namespace Titanium.Converter.Core.Rules;

/// <summary>Strategy: fills one template column from a source row.</summary>
public interface IColumnRule
{
    string Mode { get; }
    object? ValueFor(object?[] row);
}

/// <summary>What the rules need from outside: the source sheet, the template column's kind,
/// the template's other sheets (lookups) and the database's outside temperature.</summary>
public sealed record RuleContext(
    SheetData Source,
    ColumnKind TargetKind,
    Func<string, SheetData> TemplateSheet,
    OutsideTable? Outside);

internal sealed class EmptyRule : IColumnRule
{
    public string Mode => RuleModes.Empty;
    public object? ValueFor(object?[] row) => null;
}

internal sealed class SourceColumnRule(int index) : IColumnRule
{
    public string Mode => RuleModes.Source;
    public object? ValueFor(object?[] row) => row[index];
}

internal sealed class FixedValueRule(object? value) : IColumnRule
{
    public string Mode => RuleModes.Fixed;
    public object? ValueFor(object?[] row) => value;
}

/// <summary>A value per distinct key value, e.g. Sensor location per SensorID.</summary>
internal sealed class PerKeyRule(int keyIndex, IReadOnlyDictionary<string, object?> values) : IColumnRule
{
    public string Mode => RuleModes.PerKey;
    public object? ValueFor(object?[] row) =>
        Values.MatchKey(row[keyIndex], false) is string k && values.TryGetValue(k, out var v) ? v : null;
}

/// <summary>A value from another template sheet (e.g. Daily Weather Reference), matched by day or exactly.</summary>
internal sealed class LookupRule(int matchIndex, bool byDate, IReadOnlyDictionary<object, object?> table) : IColumnRule
{
    public string Mode => RuleModes.Lookup;
    public object? ValueFor(object?[] row) =>
        Values.MatchKey(row[matchIndex], byDate) is { } k && table.TryGetValue(k, out var v) ? v : null;
}

/// <summary>Outside temperature saved in the history database: the site's hour, else its day average.</summary>
internal sealed class DbOutsideRule(int dateIndex, int? timeIndex, int? siteIndex, string? site, OutsideTable table) : IColumnRule
{
    public string Mode => RuleModes.DbOutside;
    public object? ValueFor(object?[] row)
    {
        var day = Values.AsDate(row[dateIndex]);
        if (day is null) return null;
        var time = timeIndex is { } t ? Values.AsTime(row[t]) : row[dateIndex] is DateTime dt ? dt.TimeOfDay : null;
        var s = siteIndex is { } si && !Values.IsBlank(row[si]) ? Values.ShowText(row[si]) : site;
        return table.Find(s, day.Value, time?.Hours);
    }
}

internal sealed class DatePartRule(int index) : IColumnRule
{
    public string Mode => RuleModes.Date;
    public object? ValueFor(object?[] row) => Values.AsDate(row[index]) is { } d ? d.ToDateTime(TimeOnly.MinValue) : null;
}

internal sealed class TimePartRule(int index) : IColumnRule
{
    public string Mode => RuleModes.Time;
    public object? ValueFor(object?[] row) => Values.AsTime(row[index]);
}

/// <summary>Unix seconds (UTC) from a local date (+ time) in a time zone (column or fixed).</summary>
internal sealed class EpochRule(int dateIndex, int? timeIndex, int? zoneIndex, string? zone) : IColumnRule
{
    public string Mode => RuleModes.Epoch;
    public object? ValueFor(object?[] row)
    {
        var time = timeIndex is { } t ? row[t] : row[dateIndex] is DateTime d ? d : null;
        var z = zoneIndex is { } zi && !Values.IsBlank(row[zi]) ? Values.ShowText(row[zi]) : zone;
        return Values.Epoch(row[dateIndex], time, z) is { } e ? (double)e : null;
    }
}
