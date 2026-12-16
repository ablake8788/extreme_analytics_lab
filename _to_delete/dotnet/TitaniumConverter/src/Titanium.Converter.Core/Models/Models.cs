namespace Titanium.Converter.Core.Models;

/// <summary>What a column holds (decided from its first rows).</summary>
public enum ColumnKind { Empty, Text, Number, Datetime, Time }

/// <summary>One sheet as read: column names, optional units row, data rows.
/// Cell values are null, string, double, bool, DateTime (a day or a moment) or TimeSpan (a time of day).</summary>
public sealed record SheetData(
    string SheetName,
    IReadOnlyList<string> SheetNames,
    IReadOnlyList<string> Columns,
    IReadOnlyList<string?>? Units,
    IReadOnlyList<object?[]> Rows)
{
    public int IndexOf(string column)
    {
        for (var i = 0; i < Columns.Count; i++)
            if (Columns[i] == column) return i;
        return -1;
    }
}

/// <summary>A sheet before parsing: every non-empty row as it is in the file.</summary>
public sealed record RawSheet(string SheetName, IReadOnlyList<string> SheetNames, IReadOnlyList<object?[]> Rows);

public sealed record ColumnInfo(
    string Name, string? Units, ColumnKind Kind, int Distinct, IReadOnlyList<string> Choices, bool Many, object? First);

public sealed record LookupSheetInfo(string Sheet, IReadOnlyList<string> Columns, int RowCount, IReadOnlyList<ColumnKind> Kinds);

/// <summary>What the page needs to know about an uploaded file.</summary>
public sealed record FileDescription(
    IReadOnlyList<string> Sheets,
    string Sheet,
    IReadOnlyList<ColumnInfo> Columns,
    int RowCount,
    bool HasUnits,
    IReadOnlyList<object?[]> Sample,
    IReadOnlyList<LookupSheetInfo>? Lookups);

/// <summary>The rule for one template column, as the page sends it (snake_case JSON).</summary>
public sealed class MappingRule
{
    public string Mode { get; set; } = "empty";
    public string? Column { get; set; }              // source, date, time, epoch (date column)
    public string? Value { get; set; }               // fixed: the value; lookup: the value column of the sheet
    public string? Key { get; set; }                 // per_key: source key column; lookup: key column of the sheet
    public Dictionary<string, string?>? Values { get; set; }   // per_key: key value -> target value
    public string? Sheet { get; set; }               // lookup
    public string? Match { get; set; }               // lookup: source column matched against Key
    public bool ByDate { get; set; }                 // lookup: match by day
    public string? TimeColumn { get; set; }          // epoch, db_outside
    public string? TzColumn { get; set; }            // epoch
    public string? Tz { get; set; }                  // epoch: IANA time zone
    public string? SiteColumn { get; set; }          // db_outside
    public string? Site { get; set; }                // db_outside: one site for every row
    public string? DateColumn { get; set; }          // db_outside
    public bool FromDb { get; set; }                 // per_key values came from the database (shown on the page)

    public MappingRule Clone() => (MappingRule)MemberwiseClone();
}

public static class RuleModes
{
    public const string Source = "source", Fixed = "fixed", PerKey = "per_key", Lookup = "lookup",
        DbOutside = "db_outside", Date = "date", Time = "time", Epoch = "epoch", Empty = "empty";

    public static readonly IReadOnlySet<string> All =
        new HashSet<string> { Source, Fixed, PerKey, Lookup, DbOutside, Date, Time, Epoch, Empty };
}

public sealed class ColumnStats
{
    public string Mode { get; init; } = RuleModes.Empty;
    public int Filled { get; set; }
    public int Missing { get; set; }
}

/// <summary>The converted table in the template's layout.</summary>
public sealed record ConversionResult(
    string Sheet,
    IReadOnlyList<string> Columns,
    IReadOnlyList<string?>? Units,
    IReadOnlyList<object?[]> Rows,
    IReadOnlyDictionary<string, ColumnStats> Stats,
    int SourceRows);

public sealed record ConvertOptions(
    IReadOnlyDictionary<string, string>? Headers = null,
    IReadOnlyDictionary<string, string?>? Units = null,
    int? Limit = null);

/// <summary>Outside temperature by (site, day, hour); hour null = the day's average.</summary>
public sealed class OutsideTable
{
    private readonly Dictionary<(string Site, DateOnly Day, int? Hour), double> _values = new();
    public static OutsideTable Empty => new();
    public int Count => _values.Count;

    public void Set(string site, DateOnly day, int? hour, double value) => _values[(Norm(site), day, hour)] = value;

    public double? Find(string? site, DateOnly day, int? hour)
    {
        var s = Norm(site);
        if (hour is not null && _values.TryGetValue((s, day, hour), out var v)) return v;
        return _values.TryGetValue((s, day, null), out var d) ? d : null;
    }

    private static string Norm(string? s) => (s ?? "").Trim().ToLowerInvariant();
}

/// <summary>What the history database holds for the dropdowns and per-sensor details.</summary>
public sealed class DbReference
{
    public bool Available { get; init; }
    public string? Message { get; init; }
    public bool V12 { get; init; }
    public int Sensors { get; init; }
    public int Sites { get; init; }
    public Dictionary<string, List<string>> Choices { get; init; } = new();
    public Dictionary<string, Dictionary<string, string>> BySensor { get; init; } = new();
    public List<OutsideCoverage> Outside { get; init; } = new();

    public static DbReference Unavailable(string message) => new() { Available = false, Message = message };
}

public sealed record OutsideCoverage(string Site, string First, string Last, int Days);

public sealed record SavedSensor(string? Site, string? Sensor, int SensorRow, int SourceFile, int Readings, string Status);

public sealed record SaveToDbResult(string ValueColumn, IReadOnlyList<SavedSensor> Sensors, bool V12);
