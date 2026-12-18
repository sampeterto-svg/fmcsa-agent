/**
 * Google Apps Script for the FMCSA agent.
 *
 * It does two jobs through one Web app URL:
 *   1. Sheet update: POST { rows: [...] } -> rewrites "FMCSA Carriers" and "No Email".
 *   2. Email sending: POST { action: "sendEmails", emails: [...] } -> sends through
 *      the Gmail account that owns this script, with the sender name and Reply-To below.
 *   Also POST { action: "emailStatus" } -> returns the sender account and the remaining
 *   daily email quota.
 *
 * Setup:
 *   1. Open your Google Sheet -> Extensions -> Apps Script.
 *   2. Paste this file, then Save.
 *   3. In the function list pick "emailStatus" and click Run once. Allow Gmail access.
 *   4. Deploy -> Manage deployments -> pencil icon -> Version: New version -> Deploy.
 *      (Use "New deployment" the first time; keep Execute as: Me, Access: Anyone.)
 *   5. Copy the Web app URL into the GOOGLE_SHEET_WEBHOOK_URL secret.
 *
 * The email is sent from the Google account that deployed the web app.
 * Quota: about 100 recipients per day for a free Gmail account,
 * about 1500 per day for a Google Workspace account.
 */

var SENDER_NAME = 'Sam';
var REPLY_TO = 'dispatch@ascent-transport.com';

function doPost(e) {
  try {
    var payload = JSON.parse(e.postData.contents);
    var action = payload.action || 'updateSheet';
    if (action === 'emailStatus') return json(emailStatus());
    if (action === 'sendEmails') return json(sendEmails(payload));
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

function emailStatus() {
  var account = '';
  try {
    account = Session.getActiveUser().getEmail() || Session.getEffectiveUser().getEmail();
  } catch (err) {
    account = '';
  }
  return {
    ok: true,
    account: account,
    remaining: MailApp.getRemainingDailyQuota()
  };
}

function sendEmails(payload) {
  var emails = payload.emails || [];
  if (!emails.length) throw new Error('No emails in payload.');
  var name = payload.senderName || SENDER_NAME;
  var replyTo = payload.replyTo || REPLY_TO;
  var sent = [];
  var failed = [];
  var remaining = MailApp.getRemainingDailyQuota();
  for (var i = 0; i < emails.length; i++) {
    var m = emails[i];
    if (remaining <= 0) {
      failed.push({ to: m.to, error: 'Daily quota reached' });
      continue;
    }
    try {
      MailApp.sendEmail({
        to: m.to,
        subject: m.subject,
        body: m.text,
        htmlBody: m.html,
        name: name,
        replyTo: replyTo
      });
      sent.push(m.to);
    } catch (err) {
      failed.push({ to: m.to, error: String(err) });
    }
    remaining = MailApp.getRemainingDailyQuota();
  }
  return { ok: true, sent: sent, failed: failed, remaining: remaining };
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
