using Titanium.Converter.Core.Models;
using Titanium.Converter.Core.Parsing;
using Titanium.Converter.Core.Services;
using Titanium.Converter.Infrastructure.Csv;
using Titanium.Converter.Infrastructure.Excel;

namespace Titanium.Converter.Tests;

public class ExcelAndCsvTests
{
    [Fact]
    public void Excel_round_trip_keeps_dates_times_units_and_lookup_sheet()
    {
        var dir = TestData.TempDir();
        var tplPath = TestData.WriteXlsx(Path.Combine(dir, "t.xlsx"), TestData.Template(), TestData.Weather());
        var reader = new ExcelWorkbookReader();
        var tpl = SheetParser.Parse(reader.Read(tplPath));
        Assert.Equal(TestData.TemplateColumns, tpl.Columns);
        Assert.Equal("Fahrenheit", tpl.Units![12]);
        Assert.IsType<DateTime>(tpl.Rows[0][7]);
        Assert.IsType<TimeSpan>(tpl.Rows[0][8]);
        Assert.Equal(new[] { "Sheet1", "Daily Weather Reference" }, tpl.SheetNames);

        var map = MappingSuggester.Suggest(Describer.Describe(TestData.Source()),
            Describer.Describe(tpl, new[] { Describer.Lookup(SheetParser.Parse(reader.Read(tplPath, "Daily Weather Reference"))) }), tpl);
        var res = ConversionEngine.Convert(TestData.Source(), tpl, map, n => SheetParser.Parse(reader.Read(tplPath, n)));
        var outPath = Path.Combine(dir, "out", "result.xlsx");
        new ExcelWorkbookWriter().Write(res, outPath, tplPath, copyOtherSheets: true);

        var back = SheetParser.Parse(reader.Read(outPath));
        Assert.Equal(12, back.Rows.Count);
        Assert.Equal("MM/DD/YYYY", back.Units![7]);
        Assert.Equal(83.5, back.Rows[0][13]);
        Assert.Contains("Daily Weather Reference", back.SheetNames);
        Assert.Equal(new[] { "AHU 1 (channel 0)" }, ConverterService.ValueColumns(back));
        Directory.Delete(dir, true);
    }

    [Fact]
    public void Csv_with_quotes_and_semicolons()
    {
        var dir = TestData.TempDir();
        var p = Path.Combine(dir, "s.csv");
        File.WriteAllText(p, "Date;Time;Value;Note\r\n05/25/2026;11:14:29;73.5;\"a;b\"\r\n05/26/2026;11:29:02;74;\"say \"\"hi\"\"\"\r\n");
        var s = SheetParser.Parse(new CsvWorkbookReader().Read(p));
        Assert.Equal(new[] { "Date", "Time", "Value", "Note" }, s.Columns);
        Assert.Equal(74d, s.Rows[1][2]);
        Assert.Equal("a;b", s.Rows[0][3]);
        Assert.Equal("say \"hi\"", s.Rows[1][3]);
        Directory.Delete(dir, true);
    }

    [Fact]
    public void Unreadable_file_is_a_user_error()
    {
        var dir = TestData.TempDir();
        var p = Path.Combine(dir, "bad.xlsx");
        File.WriteAllText(p, "not a workbook");
        Assert.Throws<ConvertException>(() => new ExcelWorkbookReader().Read(p));
        Directory.Delete(dir, true);
    }
}
