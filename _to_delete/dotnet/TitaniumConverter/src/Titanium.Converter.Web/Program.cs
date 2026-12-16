using System.Text.Json;
using System.Text.Json.Serialization;
using Microsoft.AspNetCore.Authentication.Negotiate;
using Microsoft.AspNetCore.Http.Features;
using Titanium.Converter.Core.Models;
using Titanium.Converter.Infrastructure;
using Titanium.Converter.Web;
using Titanium.Converter.Web.Endpoints;

// Titanium File Converter - ASP.NET Core host (composition root).
var builder = WebApplication.CreateBuilder(args);
var options = builder.Configuration.GetSection(ConverterOptions.Section).Get<ConverterOptions>() ?? new ConverterOptions();
var maxBytes = Math.Max(1, options.MaxUploadMb) * 1024L * 1024L;

builder.Services.Configure<ConverterOptions>(builder.Configuration.GetSection(ConverterOptions.Section));
builder.Services.AddConverterInfrastructure(builder.Configuration);
builder.Services.AddSingleton<UploadStore>();
builder.Services.ConfigureHttpJsonOptions(o =>
{
    o.SerializerOptions.PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower;   // the page speaks snake_case
    o.SerializerOptions.PropertyNameCaseInsensitive = true;
    o.SerializerOptions.Converters.Add(new JsonStringEnumConverter(JsonNamingPolicy.SnakeCaseLower));
});
builder.Services.Configure<FormOptions>(o => o.MultipartBodyLengthLimit = maxBytes);
builder.WebHost.ConfigureKestrel(k => k.Limits.MaxRequestBodySize = maxBytes);
builder.Services.Configure<IISServerOptions>(o => o.MaxRequestBodySize = maxBytes);
if (options.RequireWindowsAuthentication)
{
    builder.Services.AddAuthentication(NegotiateDefaults.AuthenticationScheme).AddNegotiate();
    builder.Services.AddAuthorization(o => o.FallbackPolicy = o.DefaultPolicy);
}

var app = builder.Build();

// Errors as {"error": "..."}: 400 for what the user can fix, 503 when the history database is not available.
app.Use(async (ctx, next) =>
{
    try { await next(); }
    catch (Exception ex) when (ex is ConvertException or DbUnavailableException or BadHttpRequestException)
    {
        ctx.Response.StatusCode = ex switch
        {
            DbUnavailableException => StatusCodes.Status503ServiceUnavailable,
            BadHttpRequestException b => b.StatusCode,
            _ => StatusCodes.Status400BadRequest,
        };
        await ctx.Response.WriteAsJsonAsync(new { error = ex.Message });
    }
    catch (Exception ex) when (!ctx.Response.HasStarted)
    {
        app.Logger.LogError(ex, "Unhandled error on {Path}", ctx.Request.Path);
        ctx.Response.StatusCode = StatusCodes.Status500InternalServerError;
        await ctx.Response.WriteAsJsonAsync(new { error = "Something went wrong - see the app log." });
    }
});

if (options.RequireWindowsAuthentication)
{
    app.UseAuthentication();
    app.UseAuthorization();
}
app.UseDefaultFiles();
app.UseStaticFiles();
app.MapGet("/health", () => Results.Ok(new { status = "ok", app = "Titanium File Converter" }));
app.MapConverterEndpoints();
app.Run();

/// <summary>For WebApplicationFactory in the tests.</summary>
public partial class Program { }
