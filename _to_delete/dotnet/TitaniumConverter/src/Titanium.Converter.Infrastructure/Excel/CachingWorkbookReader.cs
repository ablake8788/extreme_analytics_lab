using System.Collections.Concurrent;
using Titanium.Converter.Core.Abstractions;
using Titanium.Converter.Core.Models;

namespace Titanium.Converter.Infrastructure.Excel;

/// <summary>Decorator: keeps the last few sheets read in memory (a 24,000-row workbook is read once,
/// not once per Describe / Suggest / Preview / Convert). The file's write time is part of the key.</summary>
public sealed class CachingWorkbookReader(IWorkbookReader inner, int capacity = 8) : IWorkbookReader
{
    private readonly ConcurrentDictionary<(string, string, DateTime), (RawSheet Sheet, long Used)> _cache = new();
    private long _clock;

    public bool CanRead(string path) => inner.CanRead(path);

    public RawSheet Read(string path, string? sheet = null)
    {
        var key = (Path.GetFullPath(path), sheet ?? "", File.GetLastWriteTimeUtc(path));
        if (_cache.TryGetValue(key, out var hit))
        {
            _cache[key] = (hit.Sheet, Interlocked.Increment(ref _clock));
            return hit.Sheet;
        }
        var read = inner.Read(path, sheet);
        _cache[key] = (read, Interlocked.Increment(ref _clock));
        while (_cache.Count > capacity)
        {
            var oldest = _cache.OrderBy(kv => kv.Value.Used).First().Key;
            _cache.TryRemove(oldest, out _);
        }
        return read;
    }
}
