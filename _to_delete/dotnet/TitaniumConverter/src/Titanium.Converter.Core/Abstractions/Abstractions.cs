using Titanium.Converter.Core.Models;

namespace Titanium.Converter.Core.Abstractions;

/// <summary>Reads one sheet of an .xlsx / .xlsm / .csv file as raw rows (Infrastructure: ClosedXML, CSV).</summary>
public interface IWorkbookReader
{
    bool CanRead(string path);
    RawSheet Read(string path, string? sheet = null);
}

/// <summary>Writes a conversion result as .xlsx in the template's layout.</summary>
public interface IWorkbookWriter
{
    void Write(ConversionResult result, string targetPath, string? templatePath, bool copyOtherSheets);
}

/// <summary>The report history database (PBI_Projects). Optional: Enabled = false means "not used".</summary>
public interface IHistoryRepository
{
    bool Enabled { get; }
    Task<DbReference> GetReferenceAsync(CancellationToken ct = default);
    Task<OutsideTable> GetOutsideAsync(IReadOnlyCollection<string> sites, CancellationToken ct = default);
    Task<SaveToDbResult> SaveConvertedAsync(string filePath, string fileName, SheetData converted, string? valueColumn,
                                            CancellationToken ct = default);
}
