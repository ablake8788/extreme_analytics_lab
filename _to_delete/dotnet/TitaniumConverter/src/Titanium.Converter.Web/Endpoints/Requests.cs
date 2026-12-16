using Titanium.Converter.Core.Models;

namespace Titanium.Converter.Web.Endpoints;

// JSON bodies of the page (snake_case on the wire, see Program.cs).

public sealed record SheetRequest(string? Token, string? Sheet, string? Role);

public sealed record SuggestRequest(string? SourceToken, string? TemplateToken, string? SourceSheet, string? TemplateSheet);

public sealed class ConvertRequest
{
    public string? SourceToken { get; set; }
    public string? TemplateToken { get; set; }
    public string? SourceSheet { get; set; }
    public string? TemplateSheet { get; set; }
    public Dictionary<string, MappingRule>? Mapping { get; set; }
    public Dictionary<string, string>? Headers { get; set; }
    public Dictionary<string, string?>? Units { get; set; }
    public int? Rows { get; set; }
    public string? Folder { get; set; }
    public string? Filename { get; set; }
    public bool? CopySheets { get; set; }
    public bool? Overwrite { get; set; }
}

public sealed record SaveDbRequest(string? Token, string? Filename, string? ValueColumn);
