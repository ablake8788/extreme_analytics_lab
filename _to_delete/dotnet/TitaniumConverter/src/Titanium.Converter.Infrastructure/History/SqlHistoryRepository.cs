using System.Data;
using System.Globalization;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;
using Dapper;
using Microsoft.Data.SqlClient;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;
using Titanium.Converter.Core.Abstractions;
using Titanium.Converter.Core.Models;
using Titanium.Converter.Core.Parsing;
using Titanium.Converter.Core.Services;

namespace Titanium.Converter.Infrastructure.History;

/// <summary>Repository for the report history database (schema ta / stg, version 1.1 or 1.2).
/// Reads with Dapper; stores readings through stg.RawReading (SqlBulkCopy) and ta.usp_LoadRawReadings,
/// exactly as the Python app's Save to history does.</summary>
public sealed partial class SqlHistoryRepository(IOptions<HistoryOptions> options, ILogger<SqlHistoryRepository> log)
    : IHistoryRepository
{
    private readonly HistoryOptions _o = options.Value;
    private static readonly CultureInfo Inv = CultureInfo.InvariantCulture;
    private static readonly Dictionary<string, (string Measurement, string Symbol)> UnitsMap = new(StringComparer.OrdinalIgnoreCase)
    {
        ["fahrenheit"] = ("Temperature", "°F"), ["celsius"] = ("Temperature", "°C"), ["kelvin"] = ("Temperature", "K"),
        ["percent"] = ("Percent", "%"), ["%"] = ("Percent", "%"), ["%rh"] = ("Humidity", "%RH"), ["psi"] = ("Pressure", "psi"),
        ["pa"] = ("Pressure", "Pa"), ["kw"] = ("Power", "kW"), ["kwh"] = ("Energy", "kWh"), ["cfm"] = ("Airflow", "cfm"),
        ["ppm"] = ("Concentration", "ppm"),
    };
    private static readonly Dictionary<string, int> DetailSizes = new()
    {
        ["SensorExternalId"] = 64, ["SensorCategory"] = 100, ["SensorLocation"] = 300, ["NetworkId"] = 64,
        ["Customer"] = 150, ["Address"] = 300,
    };

    public bool Enabled => _o.Enabled && !string.IsNullOrWhiteSpace(_o.ConnectionString);

    private async Task<SqlConnection> OpenAsync(CancellationToken ct)
    {
        if (!Enabled) throw new DbUnavailableException("The history database is switched off (History:Enabled = false).");
        var cn = new SqlConnection(_o.ConnectionString);
        try
        {
            await cn.OpenAsync(ct);
            return cn;
        }
        catch (Exception ex) when (ex is SqlException or InvalidOperationException)
        {
            await cn.DisposeAsync();
            throw new DbUnavailableException($"Could not connect to the history database: {ex.Message}", ex);
        }
    }

    private static async Task<bool> HasV12Async(SqlConnection cn, SqlTransaction? tx = null) =>
        await cn.ExecuteScalarAsync<int?>("SELECT COL_LENGTH('ta.Sensor', 'SensorExternalId')", transaction: tx) is not null;

    // ------------------------------------------------------------------ reference data
    private sealed class SensorRow
    {
        public string? SensorExternalId { get; set; }
        public string? SensorCategory { get; set; }
        public string? SensorLocation { get; set; }
        public string? NetworkId { get; set; }
        public string? Customer { get; set; }
        public string? Address { get; set; }
        public string SiteName { get; set; } = "";
        public string? Timezone { get; set; }
        public string? ChannelName { get; set; }
    }

    private sealed class CoverageRow
    {
        public string SiteName { get; set; } = "";
        public DateTime FirstDay { get; set; }
        public DateTime LastDay { get; set; }
        public int Days { get; set; }
    }

    public async Task<DbReference> GetReferenceAsync(CancellationToken ct = default)
    {
        await using var cn = await OpenAsync(ct);
        try
        {
            var v12 = await HasV12Async(cn);
            var details = v12 ? "se.SensorExternalId, se.SensorCategory, se.SensorLocation, se.NetworkId, se.Customer, se.Address, " : "";
            var sensors = (await cn.QueryAsync<SensorRow>(new CommandDefinition(
                $"SELECT {details}si.SiteName, si.Timezone, se.ChannelName FROM ta.Sensor AS se " +
                "JOIN ta.Site AS si ON si.SiteId = se.SiteId ORDER BY si.SiteName, se.SensorId",
                commandTimeout: _o.CommandTimeoutSeconds, cancellationToken: ct))).ToList();
            var outside = v12
                ? (await cn.QueryAsync<CoverageRow>(new CommandDefinition(
                    "SELECT si.SiteName, CAST(MIN(rr.LocalDate) AS datetime2) AS FirstDay, CAST(MAX(rr.LocalDate) AS datetime2) AS LastDay, " +
                    "COUNT(DISTINCT rr.LocalDate) AS Days FROM ta.RawReading AS rr " +
                    "JOIN ta.Sensor AS se ON se.SensorId = rr.SensorId JOIN ta.Site AS si ON si.SiteId = se.SiteId " +
                    "WHERE rr.OutsideTemperature IS NOT NULL GROUP BY si.SiteName ORDER BY si.SiteName",
                    commandTimeout: _o.CommandTimeoutSeconds, cancellationToken: ct))).ToList()
                : new List<CoverageRow>();

            var choices = DbMappingEnricher.DetailFields.Append("SensorExternalId").ToDictionary(f => f, _ => new List<string>());
            var bySensor = new Dictionary<string, Dictionary<string, string>>();
            foreach (var s in sensors)
            {
                var fields = new Dictionary<string, string?>
                {
                    ["SiteName"] = s.SiteName, ["Timezone"] = s.Timezone, ["Customer"] = s.Customer, ["Address"] = s.Address,
                    ["SensorLocation"] = s.SensorLocation, ["NetworkId"] = s.NetworkId, ["SensorCategory"] = s.SensorCategory,
                    ["SensorExternalId"] = s.SensorExternalId,
                };
                foreach (var (f, v) in fields)
                    if (!string.IsNullOrWhiteSpace(v) && !choices[f].Contains(v)) choices[f].Add(v);
                if (string.IsNullOrWhiteSpace(s.SensorExternalId)) continue;
                var key = s.SensorExternalId.Trim().ToLowerInvariant();
                if (!bySensor.TryGetValue(key, out var d)) bySensor[key] = d = new Dictionary<string, string>();
                foreach (var f in DbMappingEnricher.DetailFields)
                    if (!string.IsNullOrWhiteSpace(fields[f]) && !d.ContainsKey(f)) d[f] = fields[f]!;
            }
            return new DbReference
            {
                Available = true, V12 = v12, Sensors = sensors.Count, Sites = choices["SiteName"].Count, Choices = choices, BySensor = bySensor,
                Outside = outside.Select(o => new OutsideCoverage(o.SiteName, o.FirstDay.ToString("yyyy-MM-dd", Inv),
                                                                  o.LastDay.ToString("yyyy-MM-dd", Inv), o.Days)).ToList(),
            };
        }
        catch (SqlException ex)
        {
            throw new DbUnavailableException($"Could not read the history database: {ex.Message}", ex);
        }
    }

    // ------------------------------------------------------------------ outside temperature
    private sealed class HourRow
    {
        public string SiteName { get; set; } = "";
        public DateTime LocalDate { get; set; }
        public int H { get; set; }
        public double T { get; set; }
        public int N { get; set; }
    }

    public async Task<OutsideTable> GetOutsideAsync(IReadOnlyCollection<string> sites, CancellationToken ct = default)
    {
        var list = sites.Where(s => !string.IsNullOrWhiteSpace(s)).Select(s => s.Trim()).Distinct().Take(50).ToList();
        var table = new OutsideTable();
        if (list.Count == 0) return table;
        await using var cn = await OpenAsync(ct);
        try
        {
            var rows = await cn.QueryAsync<HourRow>(new CommandDefinition(
                "SELECT si.SiteName, CAST(rr.LocalDate AS datetime2) AS LocalDate, DATEPART(HOUR, rr.LocalTime) AS H, " +
                "AVG(CAST(rr.OutsideTemperature AS float)) AS T, COUNT(*) AS N " +
                "FROM ta.RawReading AS rr JOIN ta.Sensor AS se ON se.SensorId = rr.SensorId " +
                "JOIN ta.Site AS si ON si.SiteId = se.SiteId " +
                "WHERE rr.OutsideTemperature IS NOT NULL AND si.SiteName IN @Sites " +
                "GROUP BY si.SiteName, rr.LocalDate, DATEPART(HOUR, rr.LocalTime)",
                new { Sites = list }, commandTimeout: _o.CommandTimeoutSeconds, cancellationToken: ct));
            var days = new Dictionary<(string, DateOnly), (double Sum, int N)>();
            foreach (var r in rows)
            {
                var day = DateOnly.FromDateTime(r.LocalDate);
                table.Set(r.SiteName, day, r.H, Math.Round(r.T, 2));
                var k = (r.SiteName, day);
                var cur = days.GetValueOrDefault(k);
                days[k] = (cur.Sum + r.T * r.N, cur.N + r.N);
            }
            foreach (var ((site, day), (sum, n)) in days) table.Set(site, day, null, Math.Round(sum / n, 2));
            return table;
        }
        catch (SqlException ex)
        {
            throw new DbUnavailableException($"Could not read the outside temperature: {ex.Message}", ex);
        }
    }

    // ------------------------------------------------------------------ saving a converted file
    public async Task<SaveToDbResult> SaveConvertedAsync(string filePath, string fileName, SheetData converted, string? valueColumn,
                                                         CancellationToken ct = default)
    {
        var values = ConverterService.ValueColumns(converted);
        if (values.Count == 0) throw new ConvertException("The converted file has no value column to store.");
        var value = valueColumn is not null && values.Contains(valueColumn) ? valueColumn : values[0];
        int Find(params string[] norms) =>
            Enumerable.Range(0, converted.Columns.Count).FirstOrDefault(j => norms.Contains(Values.Norm(converted.Columns[j])), -1);
        var col = new
        {
            Value = converted.IndexOf(value),
            SensorId = Find("sensorid"), Site = Find("site", "sitename"), Tz = Find("timezone", "tz"),
            Date = Find("date"), Time = Find("time"), Epoch = Find("timestamputc", "timestamp", "epoch"), DayNight = Find("daynight"),
            Outside = Enumerable.Range(0, converted.Columns.Count).FirstOrDefault(j => Values.Norm(converted.Columns[j]).Contains("outside"), -1),
        };
        if (col.Date < 0) throw new ConvertException("The converted file has no Date column to store readings by.");
        var unit = converted.Units?[col.Value];
        var keyCols = new[] { col.SensorId, col.Site }.Where(j => j >= 0).ToArray();
        var groups = converted.Rows.Select((r, i) => (Row: r, Line: i + (converted.Units is null ? 2 : 3)))
                                   .GroupBy(x => string.Join("\u0001", keyCols.Select(j => Values.ShowText(x.Row[j]).Trim())))
                                   .ToList();
        var bytes = await File.ReadAllBytesAsync(filePath, ct);
        var sha = SHA256.HashData(bytes);
        var header = JsonSerializer.Serialize(new { columns = converted.Columns, units = converted.Units, converted = true });

        await using var cn = await OpenAsync(ct);
        var saved = new List<SavedSensor>();
        bool v12;
        try
        {
            v12 = await HasV12Async(cn);
            foreach (var g in groups)
            {
                var rows = g.ToList();
                string? One(int j)
                {
                    if (j < 0) return null;
                    var found = rows.Select(x => x.Row[j]).Where(v => !Values.IsBlank(v))
                                    .Select(v => Values.ShowText(v).Trim()).Distinct().Take(2).ToList();
                    return found.Count == 1 ? found[0] : null;
                }
                var site = One(col.Site) ?? _o.DefaultSite;
                var tz = One(col.Tz) ?? "UTC";
                var details = new Dictionary<string, string>();
                if (v12)
                    for (var j = 0; j < converted.Columns.Count; j++)
                    {
                        var f = DbMappingEnricher.FieldFor(converted.Columns[j]);
                        var key = f == "SensorExternalId" ? f : f is not null && DetailSizes.ContainsKey(f) ? f : null;
                        if (key is not null && One(j) is { } v && !details.ContainsKey(key))
                            details[key] = v.Length > DetailSizes[key] ? v[..DetailSizes[key]] : v;
                    }

                await using var tx = (SqlTransaction)await cn.BeginTransactionAsync(ct);
                var siteId = await SiteIdAsync(cn, tx, site, tz);
                var sensorId = await SensorIdAsync(cn, tx, siteId, converted.Columns[col.Value], unit, details, v12);
                var (fileId, needsLoad) = await SourceFileAsync(cn, tx, sensorId, fileName, converted.SheetName, bytes, sha, header);
                var loaded = 0;
                if (needsLoad)
                {
                    await StageAsync(cn, tx, fileId, rows, col.Date, col.Time, col.Tz, col.Epoch, col.DayNight, col.Value,
                                     v12 ? col.Outside : -1, v12, ct);
                    await cn.ExecuteAsync(new CommandDefinition("EXEC ta.usp_LoadRawReadings @SourceFileId = @Id", new { Id = fileId },
                        tx, _o.CommandTimeoutSeconds, cancellationToken: ct));
                    loaded = await cn.ExecuteScalarAsync<int?>("SELECT ReadingCount FROM ta.SourceFile WHERE SourceFileId = @Id",
                                                               new { Id = fileId }, tx) ?? 0;
                }
                await tx.CommitAsync(ct);
                saved.Add(new SavedSensor(site, One(col.SensorId), sensorId, fileId, loaded,
                                          needsLoad ? "saved" : "already in the database"));
            }
        }
        catch (SqlException ex)
        {
            log.LogWarning(ex, "Converter: saving to the history database failed");
            throw new DbUnavailableException($"Saving to the history database failed: {ex.Message}", ex);
        }
        return new SaveToDbResult(converted.Columns[col.Value], saved, v12);
    }

    private static async Task<int> SiteIdAsync(SqlConnection cn, SqlTransaction tx, string site, string tz)
    {
        site = site.Length > 100 ? site[..100] : site;
        var id = await cn.ExecuteScalarAsync<int?>("SELECT SiteId FROM ta.Site WHERE SiteName = @site", new { site }, tx);
        return id ?? await cn.ExecuteScalarAsync<int>(
            "INSERT INTO ta.Site (SiteName, Timezone) OUTPUT INSERTED.SiteId VALUES (@site, @tz)", new { site, tz }, tx);
    }

    [GeneratedRegex(@"\s*\(.*\)\s*$")]
    private static partial Regex Bracket();

    private static async Task<int> SensorIdAsync(SqlConnection cn, SqlTransaction tx, int siteId, string channel, string? unit,
                                                 Dictionary<string, string> details, bool v12)
    {
        channel = channel.Trim();
        if (channel.Length > 150) channel = channel[..150];
        var ext = details.GetValueOrDefault("SensorExternalId");
        var id = v12 && ext is not null
            ? await cn.ExecuteScalarAsync<int?>("SELECT SensorId FROM ta.Sensor WHERE SiteId = @siteId AND ChannelName = @channel " +
                                                "AND SensorExternalId = @ext", new { siteId, channel, ext }, tx)
            : await cn.ExecuteScalarAsync<int?>("SELECT TOP (1) SensorId FROM ta.Sensor WHERE SiteId = @siteId AND ChannelName = @channel " +
                                                "ORDER BY SensorId", new { siteId, channel }, tx);
        var extra = details.Where(kv => kv.Key != "SensorExternalId").ToList();
        if (id is not null)
        {
            if (v12 && extra.Count > 0)
            {
                var p = new DynamicParameters(new { id });
                foreach (var (k, v) in extra) p.Add(k, v);
                await cn.ExecuteAsync("UPDATE ta.Sensor SET " + string.Join(", ", extra.Select(kv => $"{kv.Key} = COALESCE({kv.Key}, @{kv.Key})")) +
                                      " WHERE SensorId = @id", p, tx);
            }
            return id.Value;
        }
        var (measurement, symbol) = UnitsMap.TryGetValue((unit ?? "").Trim(), out var m) ? m : ("Value", (string?)null);
        var equipment = Bracket().Replace(channel, "").Trim();
        if (equipment.Length == 0) equipment = channel;
        var prm = new DynamicParameters(new
        {
            siteId, equipment = equipment.Length > 100 ? equipment[..100] : equipment, channel, measurement,
            unit = string.IsNullOrWhiteSpace(unit) ? null : unit.Length > 30 ? unit[..30] : unit, symbol,
        });
        var cols = v12 ? details.Keys.ToList() : new List<string>();
        foreach (var k in cols) prm.Add(k, details[k]);
        return await cn.ExecuteScalarAsync<int>(
            "INSERT INTO ta.Sensor (SiteId, EquipmentName, ChannelName, Measurement, UnitName, UnitSymbol" +
            string.Concat(cols.Select(k => ", " + k)) + ") OUTPUT INSERTED.SensorId VALUES (@siteId, @equipment, @channel, @measurement, @unit, @symbol" +
            string.Concat(cols.Select(k => ", @" + k)) + ")", prm, tx);
    }

    private sealed class FileRow
    {
        public int SourceFileId { get; set; }
        public string LoadStatus { get; set; } = "";
    }

    private static async Task<(int Id, bool NeedsLoad)> SourceFileAsync(SqlConnection cn, SqlTransaction tx, int sensorId, string fileName,
                                                                       string sheet, byte[] bytes, byte[] sha, string header)
    {
        var existing = await cn.QueryFirstOrDefaultAsync<FileRow>(
            "SELECT SourceFileId, LoadStatus FROM ta.SourceFile WHERE FileSha256 = @sha AND SensorId = @sensorId", new { sha, sensorId }, tx);
        if (existing is not null) return (existing.SourceFileId, existing.LoadStatus != "Loaded");
        var name = fileName.Length > 260 ? fileName[..260] : fileName;
        var ext = Path.GetExtension(name).ToLowerInvariant();
        var id = await cn.ExecuteScalarAsync<int>(
            "INSERT INTO ta.SourceFile (SensorId, FileName, FileExtension, SheetName, FileSizeBytes, FileSha256, FileContent, HeaderJson, SourceType) " +
            "OUTPUT INSERTED.SourceFileId VALUES (@sensorId, @name, @ext, @sheet, @size, @sha, @bytes, @header, 'Upload')",
            new { sensorId, name, ext = string.IsNullOrEmpty(ext) ? ".xlsx" : ext, sheet, size = (long)bytes.Length, sha, bytes, header }, tx);
        return (id, true);
    }

    private async Task StageAsync(SqlConnection cn, SqlTransaction tx, int fileId, IReadOnlyList<(object?[] Row, int Line)> rows,
                                  int date, int time, int tz, int epoch, int dayNight, int value, int outside, bool v12, CancellationToken ct)
    {
        await cn.ExecuteAsync("DELETE FROM stg.RawReading WHERE SourceFileId = @fileId", new { fileId }, tx);
        var t = new DataTable();
        foreach (var c in new[] { "SourceFileId", "SourceRowNumber" }) t.Columns.Add(c, typeof(int));
        var textCols = new List<string> { "DateText", "TimeText", "TimezoneText", "EpochText", "DayNightText", "ValueText" };
        if (v12) textCols.Add("OutsideTempText");
        foreach (var c in textCols) t.Columns.Add(c, typeof(string));
        string? Text(object?[] r, int j, Func<object?, string?> f) => j < 0 || Values.IsBlank(r[j]) ? null : f(r[j]);
        foreach (var (r, line) in rows)
        {
            var dr = t.NewRow();
            dr["SourceFileId"] = fileId;
            dr["SourceRowNumber"] = line;
            dr["DateText"] = (object?)Text(r, date, v => Values.AsDate(v)?.ToString("yyyy-MM-dd", Inv)) ?? DBNull.Value;
            dr["TimeText"] = (object?)Text(r, time >= 0 ? time : date, v => Values.AsTime(v) is { } x ? x.ToString(@"hh\:mm\:ss", Inv) : null) ?? DBNull.Value;
            dr["TimezoneText"] = (object?)Text(r, tz, v => Cut(Values.ShowText(v), 64)) ?? DBNull.Value;
            dr["EpochText"] = (object?)Text(r, epoch, v => v is double x ? Math.Round(x).ToString("0", Inv) : Cut(Values.ShowText(v), 20)) ?? DBNull.Value;
            dr["DayNightText"] = (object?)Text(r, dayNight, v => Values.ShowText(v).Trim().ToLowerInvariant() switch
                { "day" => "Day", "night" => "Night", _ => null }) ?? DBNull.Value;
            dr["ValueText"] = (object?)Text(r, value, Number) ?? DBNull.Value;
            if (v12) dr["OutsideTempText"] = (object?)Text(r, outside, Number) ?? DBNull.Value;
            t.Rows.Add(dr);
        }
        using var bulk = new SqlBulkCopy(cn, SqlBulkCopyOptions.Default, tx)
        {
            DestinationTableName = "stg.RawReading", BatchSize = 5000, BulkCopyTimeout = _o.CommandTimeoutSeconds,
        };
        foreach (DataColumn c in t.Columns) bulk.ColumnMappings.Add(c.ColumnName, c.ColumnName);
        await bulk.WriteToServerAsync(t, ct);
    }

    private static string? Number(object? v) => v switch
    {
        double x => Math.Round(x, 4).ToString("0.####", Inv),
        string s when double.TryParse(s, NumberStyles.Float, Inv, out var x) => Math.Round(x, 4).ToString("0.####", Inv),
        _ => null,
    };

    private static string Cut(string s, int n) => s.Length > n ? s[..n] : s;
}
