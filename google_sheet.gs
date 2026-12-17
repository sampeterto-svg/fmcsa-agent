/**
 * Google Apps Script for the FMCSA agent.
 *
 * Paste this file into Extensions > Apps Script of your Google Sheet,
 * then deploy it as a Web app (Execute as: Me, Access: Anyone).
 * Copy the Web app URL into the GOOGLE_SHEET_WEBHOOK_URL environment variable.
 *
 * Each POST from the agent replaces the "FMCSA Carriers" tab with the full
 * list, and rebuilds the "No Email" tab with the carriers that still have
 * no email. When an email is found on a later run, it moves out of
 * "No Email" and appears in "FMCSA Carriers".
 */
function doPost(e) {
  try {
    var payload = JSON.parse(e.postData.contents);
    var rows = payload.rows || [];
    var sheetId = PropertiesService.getScriptProperties().getProperty('SHEET_ID');
    if (!sheetId) {
      var active = SpreadsheetApp.getActiveSpreadsheet();
      if (!active) {
        throw new Error('Set SHEET_ID in Script Properties, or bind this script to the spreadsheet.');
      }
      sheetId = active.getId();
    }
    var ss = SpreadsheetApp.openById(sheetId);
    var header = ['list_type', 'list_date', 'usdot_number', 'legal_name', 'email'];

    var all = ss.getSheetByName('FMCSA Carriers');
    if (!all) {
      all = ss.insertSheet('FMCSA Carriers');
    }
    writeTab(all, header, rows);

    var missing = rows.filter(function (r) { return !r[4]; });
    var noEmail = ss.getSheetByName('No Email');
    if (!noEmail) {
      noEmail = ss.insertSheet('No Email');
    }
    writeTab(noEmail, header, missing);

    return ContentService.createTextOutput(JSON.stringify({ ok: true, rows: rows.length, no_email: missing.length }))
      .setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: String(err) }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}

function writeTab(sheet, header, rows) {
  sheet.clearContents();
  var values = [header].concat(rows);
  sheet.getRange(1, 1, values.length, header.length).setValues(values);
}
