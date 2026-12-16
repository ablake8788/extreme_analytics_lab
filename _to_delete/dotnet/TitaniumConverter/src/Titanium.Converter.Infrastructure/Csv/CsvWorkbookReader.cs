using System.Text;
using Titanium.Converter.Core.Abstractions;
using Titanium.Converter.Core.Models;
using Titanium.Converter.Core.Parsing;

namespace Titanium.Converter.Infrastructure.Csv;

/// <summary>Reads .csv (comma, semicolon, tab or pipe; quoted fields; UTF-8 or Windows-1252).</summary>
public sealed class CsvWorkbookReader : IWorkbookReader
{
    public bool CanRead(string path) => path.EndsWith(".csv", StringComparison.OrdinalIgnoreCase);

    public RawSheet Read(string path, string? sheet = null)
    {
        string text;
        try
        {
            var bytes = File.ReadAllBytes(path);
            try { text = new UTF8Encoding(false, true).GetString(bytes); }
            catch (DecoderFallbackException) { text = Encoding.Latin1.GetString(bytes); }
        }
        catch (IOException ex) { throw new ConvertException($"Could not read the file: {ex.Message}"); }
        text = text.TrimStart('﻿');
        var sep = Detect(text);
        var rows = Parse(text, sep).Select(r => r.Select(Values.FromCsv).ToArray()).ToList();
        return new RawSheet("Sheet1", new[] { "Sheet1" }, rows);
    }

    internal static char Detect(string text)
    {
        var line = text.Split('\n', 2)[0];
        return new[] { ',', ';', '\t', '|' }.OrderByDescending(c => line.Count(ch => ch == c)).First();
    }

    internal static IEnumerable<List<string>> Parse(string text, char sep)
    {
        var row = new List<string>();
        var field = new StringBuilder();
        var quoted = false;
        for (var i = 0; i < text.Length; i++)
        {
            var ch = text[i];
            if (quoted)
            {
                if (ch == '"' && i + 1 < text.Length && text[i + 1] == '"') { field.Append('"'); i++; }
                else if (ch == '"') quoted = false;
                else field.Append(ch);
            }
            else if (ch == '"') quoted = true;
            else if (ch == sep) { row.Add(field.ToString()); field.Clear(); }
            else if (ch == '\n' || ch == '\r')
            {
                if (ch == '\r' && i + 1 < text.Length && text[i + 1] == '\n') i++;
                row.Add(field.ToString()); field.Clear();
                yield return row;
                row = new List<string>();
            }
            else field.Append(ch);
        }
        if (field.Length > 0 || row.Count > 0) { row.Add(field.ToString()); yield return row; }
    }
}
