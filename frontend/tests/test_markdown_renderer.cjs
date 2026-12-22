/**
 * Automated tests for frontend/markdown_renderer.js (zero external dependencies).
 * Run: node frontend/tests/test_markdown_renderer.cjs
 */

'use strict';

const assert = require('assert');
const md = require('../markdown_renderer.js');

function testSimpleDefinition() {
  const html = md.renderMarkdown('Photosynthesis is the process plants use to convert light into chemical energy.');
  assert(html.includes('<p class="av-md-p">Photosynthesis is the process plants use'), html);
  assert(!html.includes('<h1') && !html.includes('<h2'));
}

function testDetailedExplanation() {
  const src = [
    '## Key Steps',
    '',
    '1. Light absorption',
    '2. Calvin cycle',
    '',
    '- **Input:** Sunlight, CO2, water',
    '  - Chlorophyll captures photons',
    '- *Output:* Glucose and oxygen',
  ].join('\n');
  const html = md.renderMarkdown(src);
  assert(html.includes('<h2 class="av-md-h av-md-h2">Key Steps</h2>'), html);
  assert(html.includes('<ol class="av-md-list">'), html);
  assert(html.includes('<ul class="av-md-list">'), html);
  assert(html.includes('<strong>Input:</strong>'), html);
  assert(html.includes('<em>Output:</em>'), html);
  assert(html.includes('Chlorophyll captures photons'), html);
}

function testComparisonTable() {
  const src = [
    '| Protocol | Reliable | Overhead |',
    '| :--- | :---: | ---: |',
    '| TCP | Yes | Higher |',
    '| UDP | No | Lower |',
  ].join('\n');
  const html = md.renderMarkdown(src);
  assert(html.includes('<div class="av-md-table-wrap"><table class="av-md-table">'), html);
  assert(html.includes('<th style="text-align:center">Reliable</th>'), html);
  assert(html.includes('<td style="text-align:right">Higher</td>'), html);
  assert(html.includes('UDP'), html);
}

function testCodeBlockWithCopyAndLanguage() {
  const src = '```python\ndef add(a, b):\n    return a + b < 10\n```';
  const html = md.renderMarkdown(src);
  assert(html.includes('<span class="av-md-code-lang">python</span>'), html);
  assert(html.includes('data-av-md-copy="true"'), html);
  assert(html.includes('<pre class="av-md-pre"><code class="language-python">'), html);
  assert(html.includes('a + b &lt; 10'), html);
}

function testRawHtmlDisabledAndBadUrlsBlocked() {
  const xss = '<script>alert("xss")</script> [click](javascript:alert(1)) [d](data:text/html,hi) [ok](https://example.com) <img src=x onerror=alert(1)>';
  const html = md.renderMarkdown(xss);
  assert(!html.includes('<script>'), html);
  assert(html.includes('&lt;script&gt;'), html);
  assert(!html.includes('href="javascript:'), html);
  assert(!html.includes('href="data:'), html);
  assert(!html.includes('<img'), html);
  assert(html.includes('href="https://example.com"'), html);
  assert(html.includes('rel="noopener noreferrer"'), html);
}

function testWebVsDocumentCitationsAndMissingCitation() {
  const webCits = [
    { source_index: 1, title: 'BLS CPI Summary', url: 'https://www.bls.gov/cpi/', domain: 'bls.gov' },
  ];
  const webHtml = md.renderMarkdown('Inflation rose 2.6% [1] with no extra source [9].', { citations: webCits });
  assert(webHtml.includes('class="av-md-cite-link" href="https://www.bls.gov/cpi/"'), webHtml);
  assert(webHtml.includes('[9]'), webHtml);
  assert(!webHtml.includes('href=""') && !webHtml.includes('href="undefined"'), webHtml);

  const webFooter = md.renderSourcesList(webCits, []);
  assert(webFooter.includes('Web Sources'), webFooter);
  assert(webFooter.includes('BLS CPI Summary'), webFooter);
  assert(webFooter.includes('bls.gov'), webFooter);

  const docCits = [
    { source_index: 1, document_name: 'Employee_Policy.pdf', page_number: 2, section: 'Leave' },
  ];
  const docHtml = md.renderMarkdown('Employees get 20 leave days [1].', { citations: docCits });
  assert(docHtml.includes('class="av-md-cite-doc"'), docHtml);
  assert(!docHtml.includes('av-md-cite-link'), docHtml);

  const docFooter = md.renderSourcesList(docCits, []);
  assert(docFooter.includes('Knowledge Base Documents'), docFooter);
  assert(docFooter.includes('Employee_Policy.pdf'), docFooter);
  assert(docFooter.includes('Page 2 · Leave'), docFooter);
}

function testReportAndSearchUnavailable() {
  const reportHtml = md.renderMarkdown('# Annual Summary\n\n> Key takeaway\n\n---\n\nDetails follow.');
  assert(reportHtml.includes('<h1 class="av-md-h av-md-h1">Annual Summary</h1>'), reportHtml);
  assert(reportHtml.includes('<blockquote class="av-md-quote">'), reportHtml);
  assert(reportHtml.includes('<hr class="av-md-hr" />'), reportHtml);

  const unavailHtml = md.renderMarkdown('Web search is currently unavailable; answering from general knowledge only.');
  assert(!unavailHtml.includes('av-md-cite-link'), unavailHtml);
  assert(!unavailHtml.includes('av-md-sources'), unavailHtml);
}

const tests = [
  ['simple definition', testSimpleDefinition],
  ['detailed explanation', testDetailedExplanation],
  ['comparison table', testComparisonTable],
  ['code block with copy & lang', testCodeBlockWithCopyAndLanguage],
  ['raw HTML disabled & bad URLs blocked', testRawHtmlDisabledAndBadUrlsBlocked],
  ['web vs document citations & missing citation', testWebVsDocumentCitationsAndMissingCitation],
  ['formal report & search unavailable', testReportAndSearchUnavailable],
];

for (const [name, fn] of tests) {
  fn();
  console.log(`[PASS] ${name}`);
}
console.log(`\n${tests.length}/${tests.length} Markdown renderer tests passed.`);
