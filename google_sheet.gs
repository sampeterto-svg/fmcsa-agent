/**
 * Google Apps Script for the FMCSA agent.
 *
 * It does one job through one Web app URL:
 *   Sheet update: POST { rows: [...] } -> rewrites "FMCSA Carriers" and "No Email".
 *
 * Setup:
 *   1. Open your Google Sheet -> Extensions -> Apps Script.
 *   2. Paste this file, then Save.
 *   3. In the function list pick any function and click Run once. Allow access.
 *   4. Deploy -> Manage deployments -> pencil icon -> Version: New version -> Deploy.
 *      (Use "New deployment" the first time; set Execute as: Me, Access: Anyone.)
 *   5. Copy the Web app URL into the GOOGLE_SHEET_WEBHOOK_URL secret/variable.
 *
 * The sheet is identified by the SHEET_ID script property (set it to the
 * spreadsheet id, e.g. 1oIuT68PqSrGumkS8qcjK9WtLRvUmN34Tiq97if4m11E),
 * or by binding this script to the spreadsheet.
 */

function doPost(e) {
  try {
    var payload = JSON.parse(e.postData.contents);
    var action = payload.action || 'updateSheet';
    if (action === 'updateSheet') return json(updateSheet(payload));
    throw new Error('Unknown action: ' + action);
  } catch (err) {
    return json({ ok: false, error: String(err) });
  }
}

function json(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function updateSheet(payload) {
  var rows = payload.rows;
  if (!Array.isArray(rows)) throw new Error('rows must be an array.');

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

  return { ok: true, rows: rows.length, no_email: missing.length };
}

function writeTab(sheet, header, rows) {
  sheet.clearContents();
  var values = [header].concat(rows);
  sheet.getRange(1, 1, values.length, header.length).setValues(values);
}
