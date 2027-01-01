import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../src/discovery.js", import.meta.url), "utf8");

function page(reply) {
  const calls = [], rendered = [], events = {};
  const elements = Object.fromEntries(["discovery","matches","stop-search","next-page","search-status"].map(id =>
    [id,{addEventListener: (type,cb) => {events[id + type] = cb;}}]));
  const empty = () => [];
  elements.matches.querySelectorAll = empty;
  elements.matches.replaceChildren = node => {if (node) rendered.push(node.html);};
  elements.discovery.elements = {csrf:{value:"synthetic"}};
  elements.discovery[Symbol.iterator] = function* () {
    yield ["csrf","synthetic"];
    yield ["query","Ejemplo"];
    yield ["providers","libros"];
    yield ["language","ca"];
  };
  const fetch = async (url, opts) => {
    assert.equal(url, "/control");
    assert.equal(opts.redirect, "error");
    const values = Object.fromEntries(opts.body);
    assert.equal(values.csrf,"synthetic");
    calls.push(values);
    const data = await reply(values);
    return {ok:!!data,json:async () => data};
  };
  const document = {getElementById: id => elements[id],createElement: () => ({
    content:{querySelectorAll:empty},set innerHTML(html) {this.content.html=html;}
  })};
  vm.runInNewContext(source, {fetch,document,URLSearchParams,FormData:Map,setTimeout:fn=>fn()});
  return {
    calls,rendered,elements,
    submit: (value="catalog") => events.discoverysubmit({preventDefault(){},submitter:{value}}),
    stop: () => events["stop-searchclick"]()
  };
}

test("progressive responses keep search filters on the next page", async () => {
  let index=0;
  const p=page(({action}) => action==="discover" ? {id:"opaque"} :
    {done:++index>1,html:String(index),next_cursor: index===2 ? 1 : null});
  await p.submit("links");
  assert.equal(p.calls.length,0);
  await p.submit();
  assert.deepEqual(p.rendered,["1","2"]);
  assert.equal(p.elements["next-page"].hidden,false);
  await p.elements["next-page"].onclick();
  const next=p.calls[3];
  assert.equal(next.cursor,"1");
  assert.equal(next.language,"ca");
  assert.equal(next.providers,"libros");
  assert.equal(p.elements["next-page"].hidden,true);
});

test("cancel pending discovery even if its handle arrives late",async () => {
  let respond;
  const p=page(({action}) => action==="discover" ? new Promise(resolve => {respond=resolve;}) : {});
  const search=p.submit();
  p.stop();
  respond({id:"old"});
  await search;
  assert.equal(p.calls[1].action,"stop_search");
  assert.equal(p.calls[1].id,"old");
  assert.deepEqual(p.rendered,[]);
});

test("network failure allows another search",async () => {
  const p=page(() => null);
  await p.submit();
  assert.match(p.elements["search-status"].textContent,/vuelve a intentarlo/);
  assert.equal(p.elements["stop-search"].hidden,true);
});
