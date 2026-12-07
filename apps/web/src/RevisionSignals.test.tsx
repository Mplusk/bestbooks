// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { RevisionSignals } from './RevisionSignals';

const old='Тим не хотел уйти.', next='Тим ушёл.';
const signal=(kind:string)=>({kind,observation:kind==='negation'?'changed':'not_observed',before_count:kind==='negation'?1:0,after_count:0,
  before_evidence:kind==='negation'?[{start:4,end:6,quote:'не'}]:[],after_evidence:[]});
const impact=()=>({method:'revision-impact-v1',scene_id:'s',before_revision_id:'a',after_revision_id:'b',semantic_impact:'not_checked',can_reuse_checks:false,
  semantic_signals:{method:'semantic-signals-v1',status:'needs_review',complete_scan:true,can_reuse_checks:false,
    signals:['negation','intention','knowledge','time','number','dialogue'].map(signal)}});
const history=[{id:'a',scene_id:'s',text:old,parent_id:null},{id:'b',scene_id:'s',text:next,parent_id:'a'}];
afterEach(()=>{cleanup();vi.unstubAllGlobals();});
function renderView(disabled=false) { return render(<RevisionSignals projectId="p" sceneId="s" revisionId="b" savedText={next} disabled={disabled}/>); }
function setup(response:unknown=impact(), latest={id:'s',revision_id:'b',text:next}) {
  const paths:string[]=[];
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>{ paths.push(url); if(url.endsWith('/revisions')) return Response.json(history);
    if(url.includes('/revision-impact?')) return Response.json(response); return Response.json(latest); }));
  return paths;
}
it('compares the exact parent and verifies latest revision without calling a model', async ()=>{
  const paths=setup(); renderView(); fireEvent.click(screen.getByText('Сравнить с предыдущей версией'));
  expect(await screen.findByText(/Отрицания/)).toBeTruthy();
  expect(screen.queryByText(/Две независимые модели не обнаружили значимых изменений в фактах/)).toBeNull();
  expect(paths).toEqual(['/api/v1/projects/p/scenes/s/revisions','/api/v1/projects/p/scenes/s/revision-impact?before_revision_id=a&after_revision_id=b','/api/v1/projects/p/scenes/s']);
});
it('shows semantic agreement only when the server verifies the exact saved pair',async()=>{
  setup({...impact(), automatic_comparison:'no_difference_supported'});
  renderView(); fireEvent.click(screen.getByText('Сравнить с предыдущей версией'));
  expect(await screen.findByText(/Две независимые модели не обнаружили значимых изменений в фактах/)).toBeTruthy();
});
it('discards mismatched quotation and later changed revision', async ()=>{
  const invalid=impact(); invalid.semantic_signals.signals[0].before_evidence[0].quote='да';
  setup(invalid); renderView(); fireEvent.click(screen.getByText('Сравнить с предыдущей версией'));
  expect((await screen.findByRole('alert')).textContent).toContain('Ответ сравнения неполный');
  expect(screen.queryByText(/Отрицания/)).toBeNull();
});
it('hides results when current saved revision changed', async ()=>{
  setup(impact(),{id:'s',revision_id:'c',text:'другой'}); renderView(); fireEvent.click(screen.getByText('Сравнить с предыдущей версией'));
  expect((await screen.findByRole('alert')).textContent).toContain('Версия сцены изменилась');
  expect(screen.queryByText(/Отрицания/)).toBeNull();
});
it('does not compare unsaved text and hides a previous result when text becomes dirty', async ()=>{
  const paths=setup(); const view=renderView(); fireEvent.click(screen.getByText('Сравнить с предыдущей версией'));
  expect(await screen.findByText(/Отрицания/)).toBeTruthy();
  view.rerender(<RevisionSignals projectId="p" sceneId="s" revisionId="b" savedText={next} disabled/>);
  expect(screen.queryByText(/Отрицания/)).toBeNull(); expect(screen.getByText('Сначала сохраните изменения сцены.')).toBeTruthy();
  expect(paths.length).toBe(3);
});
it('does not show an old result after a failed retry', async ()=>{
  setup(); renderView(); fireEvent.click(screen.getByText('Сравнить с предыдущей версией'));
  expect(await screen.findByText(/Отрицания/)).toBeTruthy();
  vi.stubGlobal('fetch',vi.fn(async ()=>new Response('{}',{status:500})));
  fireEvent.click(screen.getByText('Сравнить с предыдущей версией'));
  await waitFor(()=>expect(screen.getByRole('alert')).toBeTruthy());
  expect(screen.queryByText(/Отрицания/)).toBeNull();
});
it('discards an in-flight result after the editor becomes dirty', async ()=>{
  let release:((value:Response)=>void)|undefined;
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>{
    if(url.endsWith('/revisions')) return Response.json(history);
    if(url.includes('/revision-impact?')) return new Promise<Response>(resolve=>{release=resolve;});
    return Response.json({id:'s',revision_id:'b',text:next});
  }));
  const view=renderView(); fireEvent.click(screen.getByText('Сравнить с предыдущей версией'));
  await waitFor(()=>expect(release).toBeDefined());
  view.rerender(<RevisionSignals projectId="p" sceneId="s" revisionId="b" savedText={next} disabled/>);
  release!(Response.json(impact()));
  await waitFor(()=>expect(screen.getByText('Сначала сохраните изменения сцены.')).toBeTruthy());
  expect(screen.queryByText(/Отрицания/)).toBeNull();
});
