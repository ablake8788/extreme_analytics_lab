using Microsoft.Extensions.Options;
using Titanium.Converter.Core.Models;
using Titanium.Converter.Core.Parsing;
using Titanium.Converter.Core.Services;

namespace Titanium.Converter.Web.Endpoints;

/// <summary>/api/converter/* - the same HTTP API as the Python app's Utility tab, so the same page works on both.</summary>
public static class ConverterEndpoints
{
    public static RouteGroupBuilder MapConverterEndpoints(this IEndpointRouteBuilder app)
    {
        var g = app.MapGroup("/api/converter");

        g.MapGet("/settings", (IOptions<ConverterOptions> o, IWebHostEnvironment env) =>
            Results.Ok(new { Folder = OutputFolder(o.Value, env), CanChooseFolder = o.Value.AllowAnyFolder }));

        g.MapGet("/db", async (ConverterService svc, CancellationToken ct) => Results.Ok(await svc.ReferenceAsync(ct)));

        g.MapPost("/inspect", async (HttpRequest req, ConverterService svc, UploadStore store, CancellationToken ct) =>
        {
            if (!req.HasFormContentType) throw new ConvertException("Choose a file first.");
            var form = await req.ReadFormAsync(ct);
            var file = form.Files.GetFile("file");
            var role = form["role"].ToString() is { Length: > 0 } r ? r : "source";
            if (file is null || file.Length == 0) throw new ConvertException("Choose a file first.");
            if (!UploadStore.IsAllowed(file.FileName)) throw new ConvertException("Only .xlsx, .xlsm and .csv files can be converted.");
            var token = await store.SaveAsync(file, ct);
            var d = svc.Describe(store.Resolve(token), null, role == "template");
            return Results.Ok(Inspect(d, token, file.FileName, role));
        }).DisableAntiforgery();

        g.MapPost("/sheet", (SheetRequest body, ConverterService svc, UploadStore store) =>
        {
            var path = store.Resolve(body.Token);
            var d = svc.Describe(path, body.Sheet, body.Role == "template");
            return Results.Ok(Inspect(d, body.Token!, null, body.Role));
        });

        g.MapPost("/suggest", async (SuggestRequest body, ConverterService svc, UploadStore store, CancellationToken ct) =>
        {
            var (mapping, db) = await svc.SuggestAsync(store.Resolve(body.SourceToken), body.SourceSheet,
                                                       store.Resolve(body.TemplateToken), body.TemplateSheet, ct);
            return Results.Ok(new { Mapping = mapping, Db = new { db.Available, db.Message, db.Sensors, db.Sites, db.Outside } });
        });

        g.MapPost("/preview", async (ConvertRequest body, ConverterService svc, UploadStore store, CancellationToken ct) =>
        {
            var res = await Run(body, svc, store, Math.Clamp(body.Rows ?? 15, 1, 200), ct);
            return Results.Ok(new
            {
                res.Columns, res.Units, Rows = res.Rows.Select(r => r.Select(Values.Show).ToArray()), res.SourceRows,
            });
        });

        g.MapPost("/convert", async (ConvertRequest body, ConverterService svc, UploadStore store,
                                     IOptions<ConverterOptions> o, IWebHostEnvironment env, CancellationToken ct) =>
        {
            var res = await Run(body, svc, store, null, ct);
            if (res.Rows.Count == 0) throw new ConvertException("The source file has no rows to convert.");
            var name = Values.SafeFileName(body.Filename);
            var folder = OutputFolder(o.Value, env);
            if (o.Value.AllowAnyFolder && !string.IsNullOrWhiteSpace(body.Folder))
                folder = Path.GetFullPath(Path.IsPathRooted(body.Folder.Trim()) ? body.Folder.Trim() : Path.Combine(folder, body.Folder.Trim()));
            var target = Path.Combine(folder, name);
            if (File.Exists(target) && body.Overwrite != true)
                return Results.Json(new { Exists = true, SavedTo = target, Error = $"{name} already exists in {folder} - tick Replace or change the name." },
                                    statusCode: StatusCodes.Status409Conflict);
            try { svc.Write(res, target, store.Resolve(body.TemplateToken), body.CopySheets != false); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                throw new ConvertException($"Could not save to {folder}: {ex.Message}");
            }
            var keep = store.Keep(target);
            IReadOnlyList<string> valueColumns;
            try { valueColumns = ConverterService.ValueColumns(svc.Read(store.Resolve(keep))); }
            catch (ConvertException) { valueColumns = Array.Empty<string>(); }
            var show = o.Value.AllowAnyFolder;
            return Results.Ok(new
            {
                SavedTo = show ? target : name, Folder = show ? folder : "", Filename = name, Token = keep, Rows = res.Rows.Count,
                Size = new FileInfo(target).Length,
                Missing = res.Stats.Where(kv => kv.Value.Missing > 0 && kv.Value.Mode != RuleModes.Empty).ToDictionary(kv => kv.Key, kv => kv.Value.Missing),
                EmptyColumns = res.Stats.Where(kv => kv.Value.Mode == RuleModes.Empty).Select(kv => kv.Key),
                res.Stats, ValueColumns = valueColumns,
            });
        });

        g.MapGet("/file/{token}", (string token, string? name, UploadStore store) =>
            Results.File(store.Resolve(token), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         Values.SafeFileName(name ?? token)));

        g.MapPost("/save_db", async (SaveDbRequest body, ConverterService svc, UploadStore store, CancellationToken ct) =>
            Results.Ok(await svc.SaveToDbAsync(store.Resolve(body.Token), Values.SafeFileName(body.Filename), body.ValueColumn, ct)));

        return g;
    }

    private static object Inspect(FileDescription d, string token, string? fileName, string? role) => new
    {
        d.Sheets, d.Sheet, d.Columns, d.RowCount, d.HasUnits, d.Sample, d.Lookups, Token = token, Filename = fileName, Role = role,
    };

    private static Task<ConversionResult> Run(ConvertRequest b, ConverterService svc, UploadStore store, int? limit, CancellationToken ct)
    {
        var mapping = b.Mapping ?? new Dictionary<string, MappingRule>();
        return svc.ConvertAsync(store.Resolve(b.SourceToken), b.SourceSheet, store.Resolve(b.TemplateToken), b.TemplateSheet, mapping,
                                new ConvertOptions(b.Headers, b.Units, limit), ct);
    }

    public static string OutputFolder(ConverterOptions o, IWebHostEnvironment env) =>
        Path.GetFullPath(Path.IsPathRooted(o.OutputFolder) ? o.OutputFolder : Path.Combine(env.ContentRootPath, o.OutputFolder));
}
