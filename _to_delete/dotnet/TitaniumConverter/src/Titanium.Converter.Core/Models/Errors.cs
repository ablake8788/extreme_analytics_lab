namespace Titanium.Converter.Core.Models;

/// <summary>A problem the user can fix; its message is shown on the page (HTTP 400).</summary>
public sealed class ConvertException(string message) : Exception(message);

/// <summary>The history database is switched off or cannot be reached (HTTP 503). The converter works without it.</summary>
public sealed class DbUnavailableException(string message, Exception? inner = null) : Exception(message, inner);
