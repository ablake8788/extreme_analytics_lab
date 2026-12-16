using System.Globalization;
using System.Text;
using Titanium.Converter.Core.Models;

namespace Titanium.Converter.Core.Parsing;

/// <summary>Value helpers shared by parsing, rules and writing (culture-invariant).</summary>
public static class Values
{
    private static readonly CultureInfo Inv = CultureInfo.InvariantCulture;
    private static readonly DateTime ExcelEpoch = new(1899, 12, 30);
    private static readonly string[] DateFormats =
    {
        "M/d/yyyy", "MM/dd/yyyy", "yyyy-MM-dd", "M/d/yyyy H:mm:ss", "MM/dd/yyyy HH:mm:ss", "yyyy-MM-dd HH:mm:ss",
        "yyyy-MM-ddTHH:mm:ss", "d.M.yyyy", "M/d/yy", "M/d/yyyy H:mm", "yyyy-MM-dd HH:mm", "M/d/yyyy h:mm:ss tt",
    };
    private static readonly string[] TimeFormats = { "H:mm:ss", "HH:mm:ss", "H:mm", "h:mm:ss tt", "h:mm tt" };

    public static bool IsBlank(object? v) => v is null || (v is string s && string.IsNullOrWhiteSpace(s));

    /// <summary>Lower-case letters and digits only: "Network Id" -> "networkid".</summary>
    public static string Norm(string? name)
    {
        var sb = new StringBuilder();
        foreach (var ch in name ?? "")
            if (char.IsLetterOrDigit(ch)) sb.Append(char.ToLowerInvariant(ch));
        return sb.ToString();
    }

    public static ColumnKind Kind(IEnumerable<object?> values)
    {
        var vals = values.Where(v => !IsBlank(v)).Take(500).ToList();
        if (vals.Count == 0) return ColumnKind.Empty;
        var need = Math.Max(1, (int)(vals.Count * 0.9));           // a note under a table does not change the kind
        if (vals.Count(v => v is DateTime) >= need) return ColumnKind.Datetime;
        if (vals.Count(v => v is TimeSpan) >= need) return ColumnKind.Time;
        if (vals.Count(v => v is double) >= need) return ColumnKind.Number;
        return ColumnKind.Text;
    }

    /// <summary>A value as the page shows it (dates as yyyy-MM-dd, times as HH:mm:ss).</summary>
    public static object? Show(object? v) => v switch
    {
        null => null,
        DateTime d when d.TimeOfDay == TimeSpan.Zero => d.ToString("yyyy-MM-dd", Inv),
        DateTime d => d.ToString("yyyy-MM-dd HH:mm:ss", Inv),
        TimeSpan t => new TimeSpan(t.Hours, t.Minutes, t.Seconds).ToString(@"hh\:mm\:ss", Inv),
        double x => Math.Round(x, 6),
        _ => v,
    };

    public static string ShowText(object? v) => Show(v) switch
    {
        null => "",
        double x => x.ToString("0.######", Inv),
        var o => Convert.ToString(o, Inv) ?? "",
    };

    public static DateOnly? AsDate(object? v)
    {
        switch (v)
        {
            case null: return null;
            case DateTime d: return DateOnly.FromDateTime(d);
            case double x when x is >= 20000 and <= 80000: return DateOnly.FromDateTime(ExcelEpoch.AddDays(x));   // Excel serial day
            case double x when x > 1e8: return DateOnly.FromDateTime(DateTimeOffset.FromUnixTimeSeconds((long)x).UtcDateTime);
            case double: return null;
            case string s when !string.IsNullOrWhiteSpace(s):
                var t = s.Trim();
                if (t.Length > 19) t = t[..19];
                foreach (var f in DateFormats)
                    if (DateTime.TryParseExact(t, f, Inv, DateTimeStyles.None, out var d2)) return DateOnly.FromDateTime(d2);
                return null;
            default: return null;
        }
    }

    public static TimeSpan? AsTime(object? v)
    {
        switch (v)
        {
            case null: return null;
            case DateTime d: return new TimeSpan(d.Hour, d.Minute, d.Second);
            case TimeSpan t: return new TimeSpan(t.Hours, t.Minutes, t.Seconds);
            case double x when x is >= 0 and < 1:                     // Excel fraction of a day
                var secs = (int)Math.Round(x * 86400);
                return new TimeSpan(secs / 3600 % 24, secs / 60 % 60, secs % 60);
            case string s when !string.IsNullOrWhiteSpace(s):
                var trimmed = s.Trim();
                foreach (var f in TimeFormats)
                    if (DateTime.TryParseExact(trimmed, f, Inv, DateTimeStyles.None, out var d2))
                        return new TimeSpan(d2.Hour, d2.Minute, d2.Second);
                return null;
            default: return null;
        }
    }

    /// <summary>IANA ("America/New_York") or Windows ("Eastern Standard Time") id; null if unknown. Empty = UTC.</summary>
    public static TimeZoneInfo? Zone(string? id)
    {
        if (string.IsNullOrWhiteSpace(id)) return TimeZoneInfo.Utc;
        id = id.Trim();
        if (string.Equals(id, "UTC", StringComparison.OrdinalIgnoreCase)) return TimeZoneInfo.Utc;
        try { return TimeZoneInfo.FindSystemTimeZoneById(id); }
        catch (TimeZoneNotFoundException) { }
        catch (InvalidTimeZoneException) { }
        if (TimeZoneInfo.TryConvertIanaIdToWindowsId(id, out var win))
        {
            try { return TimeZoneInfo.FindSystemTimeZoneById(win); } catch (Exception) { }
        }
        if (TimeZoneInfo.TryConvertWindowsIdToIanaId(id, out var iana))
        {
            try { return TimeZoneInfo.FindSystemTimeZoneById(iana); } catch (Exception) { }
        }
        return null;
    }

    /// <summary>Unix seconds (UTC) of a local date + time in a time zone.</summary>
    public static long? Epoch(object? date, object? time, string? zoneId)
    {
        var d = AsDate(date);
        if (d is null) return null;
        var t = AsTime(time) ?? TimeSpan.Zero;
        var zone = Zone(zoneId);
        if (zone is null) return null;
        var local = d.Value.ToDateTime(TimeOnly.FromTimeSpan(t), DateTimeKind.Unspecified);
        return new DateTimeOffset(local, zone.GetUtcOffset(local)).ToUnixTimeSeconds();
    }

    /// <summary>A key to match on: a day, or the value's text in lower case.</summary>
    public static object? MatchKey(object? v, bool byDate)
    {
        if (byDate) return AsDate(v);
        if (IsBlank(v)) return null;
        return ShowText(v).Trim().ToLowerInvariant();
    }

    /// <summary>Typed or picked text as a number / day / time when the template column holds those.</summary>
    public static object? Typed(string? text, ColumnKind kind)
    {
        if (text is null) return null;
        var s = text.Trim();
        if (s.Length == 0) return null;
        return kind switch
        {
            ColumnKind.Number when double.TryParse(s, NumberStyles.Float, Inv, out var x) => x,
            ColumnKind.Datetime when AsDate(s) is { } d => d.ToDateTime(TimeOnly.MinValue),
            ColumnKind.Time when AsTime(s) is { } t => t,
            _ => s,
        };
    }

    /// <summary>CSV text as a number when it looks like one.</summary>
    public static object? FromCsv(string raw)
    {
        var s = raw.Trim();
        if (s.Length == 0) return null;
        if (double.TryParse(s, NumberStyles.Float, Inv, out var x) && !s.Contains(',')) return x;
        return s;
    }

    public static string SafeFileName(string? name, string fallback = "converted.xlsx")
    {
        var n = (name ?? "").Trim().Replace('\\', '/');
        n = n.Contains('/') ? n[(n.LastIndexOf('/') + 1)..] : n;
        var invalid = new HashSet<char>("<>:\"/\\|?*");
        var sb = new StringBuilder();
        var lastWasBad = false;
        foreach (var ch in n)
        {
            var bad = invalid.Contains(ch) || ch < 32;
            if (bad && !lastWasBad) sb.Append('_');
            if (!bad) sb.Append(ch);
            lastWasBad = bad;
        }
        n = sb.ToString().Trim(' ', '.');
        if (n.Length == 0) n = fallback;
        foreach (var ext in new[] { ".xlsm", ".xls", ".csv" })
            if (n.EndsWith(ext, StringComparison.OrdinalIgnoreCase)) n = n[..^ext.Length];
        if (!n.EndsWith(".xlsx", StringComparison.OrdinalIgnoreCase)) n += ".xlsx";
        return n.Length > 150 ? n[..146] + ".xlsx" : n;
    }
}
