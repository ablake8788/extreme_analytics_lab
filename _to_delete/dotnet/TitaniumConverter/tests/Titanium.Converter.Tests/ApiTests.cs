using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Text.Json;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Mvc.Testing;

namespace Titanium.Converter.Tests;

/// <summary>The HTTP API end to end (in memory): upload, suggest, preview, convert, download - history switched off.</summary>
public class ApiTests : IClassFixture<WebApplicationFactory<Program>>
{
    private readonly WebApplicationFactory<Program> _factory;
    private readonly string _dir = TestData.TempDir();

    public ApiTests(WebApplicationFactory<Program> factory)
    {
        _factory = factory.WithWebHostBuilder(b =>
        {
            b.UseEnvironment("Testing");
            b.UseSetting("Converter:OutputFolder", Path.Combine(_dir, "converted"));
            b.UseSetting("Converter:UploadFolder", Path.Combine(_dir, "uploads"));
            b.UseSetting("History:Enabled", "false");
        });
    }

    private async Task<JsonElement> Upload(HttpClient c, string path, string name, string role)
    {
        using var form = new MultipartFormDataContent();
        var file = new ByteArrayContent(await File.ReadAllBytesAsync(path));
        file.Headers.ContentType = new MediaTypeHeaderValue("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
        form.Add(file, "file", name);
        form.Add(new StringContent(role), "role");
        var r = await c.PostAsync("/api/converter/inspect", form);
        Assert.Equal(HttpStatusCode.OK, r.StatusCode);
        return await r.Content.ReadFromJsonAsync<JsonElement>();
    }

    [Fact]
    public async Task Full_flow()
    {
        var c = _factory.CreateClient();
        var src = TestData.WriteXlsx(Path.Combine(_dir, "s.xlsx"), TestData.Source());
        var tpl = TestData.WriteXlsx(Path.Combine(_dir, "t.xlsx"), TestData.Template(), TestData.Weather());
        var s = await Upload(c, src, "2_sensors.xlsx", "source");
        var t = await Upload(c, tpl, "template.xlsx", "template");
        Assert.Equal(12, s.GetProperty("row_count").GetInt32());
        Assert.Equal("Daily Weather Reference", t.GetProperty("lookups")[0].GetProperty("sheet").GetString());
        Assert.Equal("datetime", s.GetProperty("columns")[3].GetProperty("kind").GetString());

        var body = new Dictionary<string, object?> { ["source_token"] = s.GetProperty("token").GetString(), ["template_token"] = t.GetProperty("token").GetString() };
        var sg = await (await c.PostAsJsonAsync("/api/converter/suggest", body)).Content.ReadFromJsonAsync<JsonElement>();
        Assert.False(sg.GetProperty("db").GetProperty("available").GetBoolean());
        var mapping = sg.GetProperty("mapping");
        Assert.Equal("lookup", mapping.GetProperty("Outside Temperature ").GetProperty("mode").GetString());

        body["mapping"] = mapping;
        body["rows"] = 3;
        var pv = await (await c.PostAsJsonAsync("/api/converter/preview", body)).Content.ReadFromJsonAsync<JsonElement>();
        Assert.Equal(3, pv.GetProperty("rows").GetArrayLength());
        Assert.Equal(83.5, pv.GetProperty("rows")[0][13].GetDouble());

        body["filename"] = "out.xlsx";
        var conv = await c.PostAsJsonAsync("/api/converter/convert", body);
        var d = await conv.Content.ReadFromJsonAsync<JsonElement>();
        Assert.Equal(HttpStatusCode.OK, conv.StatusCode);
        Assert.Equal(12, d.GetProperty("rows").GetInt32());
        Assert.True(File.Exists(Path.Combine(_dir, "converted", "out.xlsx")));
        Assert.Equal("AHU 1 (channel 0)", d.GetProperty("value_columns")[0].GetString());
        Assert.Equal(HttpStatusCode.Conflict, (await c.PostAsJsonAsync("/api/converter/convert", body)).StatusCode);

        var dl = await c.GetAsync($"/api/converter/file/{d.GetProperty("token").GetString()}?name=out.xlsx");
        Assert.Equal(HttpStatusCode.OK, dl.StatusCode);
        Assert.Equal((byte)'P', (await dl.Content.ReadAsByteArrayAsync())[0]);

        var save = await c.PostAsJsonAsync("/api/converter/save_db", new { token = d.GetProperty("token").GetString(), filename = "out.xlsx" });
        Assert.Equal(HttpStatusCode.ServiceUnavailable, save.StatusCode);
    }

    [Fact]
    public async Task Tokens_cannot_name_other_files()
    {
        var c = _factory.CreateClient();
        var r = await c.PostAsJsonAsync("/api/converter/sheet", new { token = "..\\appsettings.json" });
        Assert.Equal(HttpStatusCode.BadRequest, r.StatusCode);
        var db = await c.GetFromJsonAsync<JsonElement>("/api/converter/db");
        Assert.False(db.GetProperty("available").GetBoolean());
    }
}
