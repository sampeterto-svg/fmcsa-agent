/**
 * Google Apps Script for the FMCSA agent.
 * Paste this into your Google Sheet: Extensions -> Apps Script.
 * Then: Deploy -> New deployment -> Web app -> Execute as: Me -> Who has access: Anyone.
 */

function doPost(e) {
  try {
    var payload = JSON.parse(e.postData.contents);
    if (!payload || !Array.isArray(payload.rows)) {
      return json({ ok: false, error: 'rows must be an array.' });
    }
    return json(updateSheet(payload.rows));
  } catch (err) {
    return json({ ok: false, error: String(err) });
  }
}

function json(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function updateSheet(rows) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  if (!ss) {
    throw new Error('This script must be bound to a spreadsheet. Open it via Extensions -> Apps Script from your sheet.');
  }
  var header = ['list_type', 'list_date', 'usdot_number', 'legal_name', 'email'];

  var all = ss.getSheetByName('FMCSA Carriers');
  if (!all) all = ss.insertSheet('FMCSA Carriers');
  writeTab(all, header, rows);

  var missing = rows.filter(function (r) { return !r[4]; });
  var noEmail = ss.getSheetByName('No Email');
  if (!noEmail) noEmail = ss.insertSheet('No Email');
  writeTab(noEmail, header, missing);

  return { ok: true, rows: rows.length, no_email: missing.length };
}

function writeTab(sheet, header, rows) {
  sheet.clearContents();
  var values = [header].concat(rows);
  sheet.getRange(1, 1, values.length, header.length).setValues(values);
}
