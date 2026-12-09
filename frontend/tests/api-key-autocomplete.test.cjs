const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const app = path.resolve(__dirname, "../../app");
const template = fs.readFileSync(path.join(app, "templates/lanmatrix/admin.html"), "utf8");
const inputs = template.match(/<input\b[^<>]*>/g) || [];

function inputById(id) {
  const matches = inputs.filter((tag) => tag.includes(`id="${id}"`));
  assert.equal(matches.length, 1, `Expected exactly one input with id="${id}"`);
  return matches[0];
}

function attribute(tag, name) {
  const match = tag.match(new RegExp(`\\s${name}="([^"]*)"`));
  return match ? match[1] : undefined;
}

test("the LLM gateway API key field is a password input that browser password managers leave alone", () => {
  const tag = inputById("lm-ai-key");

  // The field still masks the pasted key.
  assert.equal(attribute(tag, "type"), "password");
  // autocomplete="off" marks this as an API credential, not a login password,
  // so browsers neither offer to save it nor autofill a saved password into it.
  assert.equal(attribute(tag, "autocomplete"), "off");
  assert.equal(attribute(tag, "value"), undefined);
  assert.doesNotMatch(tag, /\*\*\*set\*\*\*/);
});

test("project AI drafts link to global settings instead of requesting the credential", () => {
  const drafts = fs.readFileSync(path.join(app, "templates/lanmatrix/ai_drafts.html"), "utf8");
  const script = fs.readFileSync(path.join(app, "static/js/lanmatrix/ai_drafts.js"), "utf8");
  assert.doesNotMatch(drafts, /lm-ai-set-|type="password"/);
  assert.match(drafts, /url_for\('lanmatrix_pages.admin_console', tab='ai'\)/);
  assert.doesNotMatch(script, /aiGetSettings|aiPutSettings|ai_api_key/);
});
