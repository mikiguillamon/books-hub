import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../src/upload.js", import.meta.url), "utf8");

function page(names, reply, progress = () => ({ok:false})) {
    const rows = [];
    const file = {files: names.map(name => ({name, size: 12}))};
    const button = {};
    let submit;
    const elements = {
        upload: {
            elements: {file}, dataset: {limit: "1000", catalog: "yes"},
            querySelector: () => button,
            addEventListener: (_, fn) => {submit = fn;},
        },
        "upload-status": {},
        "batch-hint": {},
        "upload-results": {replaceChildren() {}, append: row => rows.push(row)}
    };
    const calls = [];
    const fetch = async (url, opts) => {
        assert.equal(url, "/control");
        assert.equal(opts.redirect, "error");
        if (opts.body.get("action") === "progress") return progress(opts.body);
        calls.push([opts.body.get("file").name, opts.body.get("key")]);
        await Promise.resolve();
        return reply(calls.length);
    };
    const document = {getElementById: id => elements[id], createElement: () => ({dataset:{}, append: function(_, link) {this.link = link;}})};
    const context = {document, fetch, crypto: {randomUUID: () => String(calls.length)}, FormData: Map, URLSearchParams, setTimeout: fn => fn()};
    elements.upload[Symbol.iterator] = function* () {yield ["csrf", "session"]};
    vm.runInNewContext(source, {...context, window: context});
    assert.ok(file.multiple);
    return {rows, calls, button, run: () => submit({preventDefault() {}})};
}

test("one request per book, no zip or duplicate resubmission", async () => {
    const state = [{state:"queued", job_id:"job"}, {error:"duplicate"}, {state:"quarantined"}];
    const p = page(["a.epub","a.zip","b.epub","c.pdf"], i => ({ok:true, json:async () => state[i-1]}));
    await p.run();
    assert.deepEqual(p.calls, [["a.epub","0"],["b.epub","1"],["c.pdf","2"]]);
    for (const [i, text] of ["En cola","Apple Books","recibido","cuarentena"].entries()) {
        assert.ok(p.rows[i].textContent.includes(text));
    }
    assert.equal(p.button.disabled, false);
});

test("stop on session loss and never replay an ambiguous upload", async () => {
    const p = page(["a.epub","b.epub"], () => ({ok:false, status:403}));
    await p.run();
    assert.equal(p.calls.length, 1);
    assert.ok(p.rows[0].textContent.includes("Actividad"));
});

test("monitor the uploaded jobs without replaying files and link only confirmed books", async () => {
    let count = 0;
    const p = page(["a.epub","b.epub"], i => ({ok:true, json:async () => ({state:"queued", job_id:String(i)})}),
        data => {
            assert.equal(data.get("csrf"), "session");
            assert.equal(data.get("ids"), count++ ? "2" : "1,2");
            return {ok:true, json:async () => ({
                1:{state:"ready", book_id:12},
                2:count === 1 ? {state:"processing"} : {state:"review", error:"cwa_duplicate"}
            })};
        });
    await p.run();
    assert.equal(count, 2);
    assert.equal(p.calls.length, 2);
    assert.ok(p.rows[0].textContent.includes("En biblioteca"));
    assert.equal(p.rows[0].link.href,"/book/12");
    assert.ok(p.rows[1].textContent.includes("duplicado"));
    assert.equal(p.rows[1].link, undefined);
});

test("reject oversized batches before uploading", async () => {
    const p = page(Array(51).fill("a.epub"), () => assert.fail());
    await p.run();
    assert.equal(p.calls.length, 0);
});
