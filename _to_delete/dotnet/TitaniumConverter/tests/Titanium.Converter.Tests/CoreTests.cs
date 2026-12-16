using Titanium.Converter.Core.Models;
using Titanium.Converter.Core.Parsing;
using Titanium.Converter.Core.Services;

namespace Titanium.Converter.Tests;

public class ValuesTests
{
    [Theory]
    [InlineData("05/25/2026", 2026, 5, 25)]
    [InlineData("2026-05-25", 2026, 5, 25)]
    [InlineData("2026-05-25 11:14:29", 2026, 5, 25)]
    public void Dates_from_text(string text, int y, int m, int d) => Assert.Equal(new DateOnly(y, m, d), Values.AsDate(text));

    [Fact]
    public void Dates_from_excel_serial_and_unix_seconds()
    {
        Assert.Equal(new DateOnly(2026, 5, 25), Values.AsDate(46167d));
        Assert.Equal(new DateOnly(2026, 5, 25), Values.AsDate(1779714869d));
        Assert.Null(Values.AsDate(12.5));
    }

    [Fact]
    public void Times_and_epoch()
    {
        Assert.Equal(new TimeSpan(9, 14, 29), Values.AsTime("09:14:29"));
        Assert.Equal(new TimeSpan(12, 0, 0), Values.AsTime(0.5));
        Assert.Equal(1779714869, Values.Epoch("05/25/2026", "09:14:29", "America/New_York"));   // same as the Python app
        Assert.Null(Values.Epoch("05/25/2026", "09:14:29", "Mars/Base"));
    }

    [Fact]
    public void Safe_file_names()
    {
        Assert.Equal("evil.xlsx", Values.SafeFileName("..\\..\\evil.csv"));
        Assert.Equal("converted.xlsx", Values.SafeFileName(""));
        Assert.Equal("a_b.xlsx", Values.SafeFileName("a:b"));
        Assert.Equal("networkid", Values.Norm("Network Id"));
    }
}

public class SheetParserTests
{
    private static RawSheet Raw(params object?[][] rows) => new("Sheet1", new[] { "Sheet1" }, rows);

    [Fact]
    public void Finds_header_units_row_and_data()
    {
        var s = SheetParser.Parse(Raw(
            new object?[] { "Date", "Value", "Outside" },
            new object?[] { "MM/DD/YYYY", "Fahrenheit", "Fahrenheit" },
            new object?[] { new DateTime(2026, 5, 25), 73.5, null },
            new object?[] { new DateTime(2026, 5, 26), 74.0, null },
            new object?[] { null, null, null }));
        Assert.Equal(new[] { "Date", "Value", "Outside" }, s.Columns);
        Assert.Equal("Fahrenheit", s.Units![1]);      // a unit over a column with no values yet does not count against it
        Assert.Equal(2, s.Rows.Count);
    }

    [Fact]
    public void Duplicate_names_and_no_units()
    {
        var s = SheetParser.Parse(Raw(new object?[] { "A", "A", null }, new object?[] { "x", 1d, null }));
        Assert.Equal(new[] { "A", "A (2)" }, s.Columns);
        Assert.Null(s.Units);
    }

    [Fact]
    public void Empty_sheet_is_a_user_error() =>
        Assert.Throws<ConvertException>(() => SheetParser.Parse(Raw(new object?[] { null })));
}

public class ConversionTests
{
    private static (Dictionary<string, MappingRule> Map, FileDescription Src, FileDescription Tpl) Suggest()
    {
        var src = Describer.Describe(TestData.Source());
        var tpl = Describer.Describe(TestData.Template(), new[] { Describer.Lookup(TestData.Weather()) });
        return (MappingSuggester.Suggest(src, tpl, TestData.Template()), src, tpl);
    }

    private static SheetData Sheet(string name) =>
        name == "Daily Weather Reference" ? TestData.Weather() : throw new ConvertException($"no sheet {name}");

    [Fact]
    public void Suggestion_matches_the_python_app()
    {
        var (m, _, _) = Suggest();
        Assert.Equal(RuleModes.Fixed, m["Customer"].Mode);
        Assert.Equal("La-Z-Boy", m["Customer"].Value);
        Assert.Equal("SensorID", m["Network Id"].Column);
        Assert.Equal(RuleModes.PerKey, m["Sensor location"].Mode);
        Assert.Equal("2nd floor office (channel 0)", m["Sensor location"].Values![TestData.Ids[1]]);
        Assert.Equal(RuleModes.Lookup, m["Outside Temperature "].Mode);
        Assert.Equal("Daily temperature (°F)", m["Outside Temperature "].Value);
    }

    [Fact]
    public void Converts_every_row_with_the_lookup()
    {
        var (m, _, _) = Suggest();
        var res = ConversionEngine.Convert(TestData.Source(), TestData.Template(), m, Sheet);
        Assert.Equal(12, res.Rows.Count);
        var row = res.Columns.Zip(res.Rows[0]).ToDictionary(x => x.First, x => x.Second);
        Assert.Equal("La-Z-Boy", row["Customer"]);
        Assert.Equal(83.5, row["Outside Temperature "]);
        Assert.Equal(new DateTime(2026, 5, 25), row["Date"]);
        Assert.Equal(0, res.Stats["Outside Temperature "].Missing);
        Assert.Equal("MM/DD/YYYY", res.Units![7]);
    }

    [Fact]
    public void Rules_headers_units_and_epoch()
    {
        var m = new Dictionary<string, MappingRule>
        {
            ["Customer"] = new() { Mode = "fixed", Value = "Acme" },
            ["Timestamp (UTC)"] = new() { Mode = "epoch", Column = "Date", TimeColumn = "Time", TzColumn = "Timezone" },
            ["Time"] = new() { Mode = "time", Column = "Time" },
            ["AHU 1 (channel 0)"] = new() { Mode = "source", Column = "AHU 1 (channel 0)" },
        };
        var res = ConversionEngine.Convert(TestData.Source(), TestData.Template(), m, Sheet, null,
            new ConvertOptions(new Dictionary<string, string> { ["AHU 1 (channel 0)"] = "Sales floor #2 (channel 0)" },
                               new Dictionary<string, string?> { ["Customer"] = "name" }));
        var row = res.Columns.Zip(res.Rows[0]).ToDictionary(x => x.First, x => x.Second);
        Assert.Equal(1779714869d, row["Timestamp (UTC)"]);
        Assert.Equal("Acme", row["Customer"]);
        Assert.Contains("Sales floor #2 (channel 0)", res.Columns);
        Assert.Equal("name", res.Units![0]);
        Assert.Equal(RuleModes.Empty, res.Stats["Address"].Mode);
    }

    [Fact]
    public void Bad_rules_give_messages()
    {
        var ex = Assert.Throws<ConvertException>(() => ConversionEngine.Convert(TestData.Source(), TestData.Template(),
            new Dictionary<string, MappingRule> { ["Site"] = new() { Mode = "source", Column = "Nope" } }, Sheet));
        Assert.Contains("no column 'Nope'", ex.Message);
        ex = Assert.Throws<ConvertException>(() => ConversionEngine.Convert(TestData.Source(), TestData.Template(),
            new Dictionary<string, MappingRule> { ["Timestamp (UTC)"] = new() { Mode = "epoch", Column = "Date", Tz = "Mars/Base" } }, Sheet));
        Assert.Contains("time zone", ex.Message);
    }

    [Fact]
    public void Outside_temperature_from_the_database()
    {
        var table = new OutsideTable();
        table.Set("La-Z-Boy Jensen Beach", new DateOnly(2026, 5, 25), 9, 80.0);
        table.Set("La-Z-Boy Jensen Beach", new DateOnly(2026, 5, 25), 21, 76.0);
        table.Set("La-Z-Boy Jensen Beach", new DateOnly(2026, 5, 26), null, 82.0);
        var m = new Dictionary<string, MappingRule>
        {
            ["Outside Temperature "] = new() { Mode = "db_outside", SiteColumn = "Site", DateColumn = "Date", TimeColumn = "Time" },
        };
        var res = ConversionEngine.Convert(TestData.Source(), TestData.Template(), m, Sheet, table);
        var j = res.Columns.ToList().IndexOf("Outside Temperature ");
        Assert.Equal(new object?[] { 80.0, 76.0, 82.0, 82.0, null, null }, res.Rows.Take(6).Select(r => r[j]).ToArray());
        Assert.Equal(4, res.Stats["Outside Temperature "].Missing);
    }

    [Fact]
    public void Database_fills_blanks_and_keeps_template_values()
    {
        var (m, src, tpl) = Suggest();
        m["Address"] = new MappingRule();
        var db = new DbReference
        {
            Available = true,
            BySensor = new() { [TestData.Ids[0].ToLowerInvariant()] = new() { ["Address"] = "DB address", ["SensorLocation"] = "DB lobby" } },
            Outside = new() { new OutsideCoverage("La-Z-Boy Jensen Beach", "2026-05-25", "2026-05-27", 3) },
        };
        DbMappingEnricher.FillPerSensor(m, src, tpl, db);
        Assert.True(m["Address"].FromDb);
        Assert.Equal("DB address", m["Address"].Values![TestData.Ids[0]]);
        Assert.Equal("1st Floor Lobby (channel 0)", m["Sensor location"].Values![TestData.Ids[0]]);   // template wins

        var noLookup = tpl with { Lookups = Array.Empty<LookupSheetInfo>() };
        var m2 = MappingSuggester.Suggest(src, noLookup, TestData.Template());
        DbMappingEnricher.SuggestOutside(m2, src, noLookup, db);
        Assert.Equal(RuleModes.DbOutside, m2["Outside Temperature "].Mode);
        Assert.Equal("Site", m2["Outside Temperature "].SiteColumn);
    }
}
