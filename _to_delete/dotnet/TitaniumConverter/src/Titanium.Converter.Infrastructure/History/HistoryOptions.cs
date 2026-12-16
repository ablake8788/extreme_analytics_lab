namespace Titanium.Converter.Infrastructure.History;

/// <summary>appsettings.json "History": the report history database (PBI_Projects).</summary>
public sealed class HistoryOptions
{
    public const string Section = "History";
    public bool Enabled { get; set; }
    /// <summary>e.g. "Server=.\\SQLEXPRESS1;Database=PBI_Projects;Integrated Security=true;TrustServerCertificate=true;Encrypt=true"
    /// - keep passwords out of appsettings.json (user secrets or environment variable History__ConnectionString).</summary>
    public string ConnectionString { get; set; } = "";
    public int CommandTimeoutSeconds { get; set; } = 120;
    public string DefaultSite { get; set; } = "Uploaded files";
}
