using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Titanium.Converter.Core.Abstractions;
using Titanium.Converter.Core.Services;
using Titanium.Converter.Infrastructure.Csv;
using Titanium.Converter.Infrastructure.Excel;
using Titanium.Converter.Infrastructure.History;

namespace Titanium.Converter.Infrastructure;

/// <summary>Composition root helper: one call wires the Core abstractions to these adapters.</summary>
public static class DependencyInjection
{
    public static IServiceCollection AddConverterInfrastructure(this IServiceCollection services, IConfiguration configuration)
    {
        services.Configure<HistoryOptions>(configuration.GetSection(HistoryOptions.Section));
        services.AddSingleton<IWorkbookReader>(_ => new CachingWorkbookReader(new ExcelWorkbookReader()));
        services.AddSingleton<IWorkbookReader>(_ => new CachingWorkbookReader(new CsvWorkbookReader()));
        services.AddSingleton<IWorkbookWriter, ExcelWorkbookWriter>();
        services.AddSingleton<IHistoryRepository, SqlHistoryRepository>();
        services.AddSingleton<ConverterService>();
        return services;
    }
}
