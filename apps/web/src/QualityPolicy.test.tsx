// @vitest-environment jsdom
import {expect,it} from 'vitest';
import {render,fireEvent} from '@testing-library/react';
import {QualityFields,qualityValues} from './QualityPolicy';

it('keeps custom thresholds when switching modes and saves audience and device rules',()=>{
  const view=render(<form><QualityFields values={{lqe_thresholds:{style:91},lqe_age_rules:{'4–6':'Мягкие приключения'}}}/></form>);
  const read=()=>qualityValues(new FormData(view.container.querySelector('form')!));
  const select=(name:string,value:string)=>fireEvent.change(view.getByLabelText(name),{target:{value}});
  select('Профиль проверки','draft');
  expect(read()).toMatchObject({lqe_mode:'draft',lqe_minimum:80,lqe_thresholds:{style:75,plot:95}});
  select('Профиль проверки','enhanced');
  expect(read()).toMatchObject({lqe_minimum:93,lqe_thresholds:{style:88}});
  select('Профиль проверки','standard');
  select('Возраст читателя','4–6');
  select('Допустимые выражения и намеренные приёмы','Рефрен');
  expect(read()).toMatchObject({lqe_thresholds:{style:91},lqe_devices:'Рефрен',lqe_audience:'4–6',lqe_age_rules:{'4–6':'Мягкие приключения'}});
});