namespace Titanium.Converter.Web;

/// <summary>appsettings.json "Converter".</summary>
public sealed class ConverterOptions
{
    public const string Section = "Converter";
    /// <summary>Where results are saved; relative = next to the app (ContentRoot).</summary>
    public string OutputFolder { get; set; } = "converted";
    /// <summary>true on the PC: another folder may be typed on the page. false on a server: always OutputFolder.</summary>
    public bool AllowAnyFolder { get; set; } = true;
    public string UploadFolder { get; set; } = "App_Data/uploads";
    public int MaxUploadMb { get; set; } = 50;
    public int UploadMaxAgeHours { get; set; } = 24;
    /// <summary>true = Windows sign-in (Negotiate) for every page and API call (for a server).</summary>
    public bool RequireWindowsAuthentication { get; set; }
}
