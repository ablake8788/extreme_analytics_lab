using Microsoft.Extensions.Options;
using Titanium.Converter.Core.Models;

namespace Titanium.Converter.Web;

/// <summary>Uploaded files and results under random tokens ("&lt;32 hex&gt;.xlsx"). Only such tokens are accepted
/// back, so a request can never name another path. Old files are removed at start-up.</summary>
public sealed class UploadStore
{
    private static readonly string[] Allowed = { ".xlsx", ".xlsm", ".csv" };
    private readonly string _root;

    public UploadStore(IOptions<ConverterOptions> options, IWebHostEnvironment env, ILogger<UploadStore> log)
    {
        var o = options.Value;
        _root = Path.GetFullPath(Path.IsPathRooted(o.UploadFolder) ? o.UploadFolder : Path.Combine(env.ContentRootPath, o.UploadFolder));
        Directory.CreateDirectory(_root);
        var cutoff = DateTime.UtcNow.AddHours(-Math.Max(1, o.UploadMaxAgeHours));
        foreach (var f in Directory.EnumerateFiles(_root))
        {
            try { if (File.GetLastWriteTimeUtc(f) < cutoff) File.Delete(f); }
            catch (IOException ex) { log.LogInformation("Upload not removed: {File} ({Message})", f, ex.Message); }
        }
    }

    public static bool IsAllowed(string fileName) => Allowed.Any(e => fileName.EndsWith(e, StringComparison.OrdinalIgnoreCase));

    public async Task<string> SaveAsync(IFormFile file, CancellationToken ct)
    {
        var ext = file.FileName.EndsWith(".csv", StringComparison.OrdinalIgnoreCase) ? ".csv" : ".xlsx";
        var token = Guid.NewGuid().ToString("N") + ext;
        await using var s = File.Create(Path.Combine(_root, token));
        await file.CopyToAsync(s, ct);
        return token;
    }

    public string Keep(string path)
    {
        var token = Guid.NewGuid().ToString("N") + ".xlsx";
        File.Copy(path, Path.Combine(_root, token));
        return token;
    }

    /// <summary>The file of a token, or a ConvertException the user can act on.</summary>
    public string Resolve(string? token)
    {
        if (string.IsNullOrEmpty(token) || !token.All(c => char.IsAsciiLetterOrDigit(c) || c == '.') || !IsAllowed(token))
            throw new ConvertException("The file is no longer there - upload it again.");
        var p = Path.Combine(_root, token);
        return File.Exists(p) ? p : throw new ConvertException("The file is no longer there - upload it again.");
    }
}
