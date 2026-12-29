/**
 * 阅读器正文字体清单（对齐 Android util/ReaderFont.kt）。
 *
 * 🔴 为什么不能照安卓的六个选项硬列：
 *    安卓那边用 Typeface.create(family) 探测「这台机器到底有没有这个族」，
 *    探不到就不上架 —— 否则用户选了「楷体」看到的还是黑体，会以为 APP 坏了。
 *    HarmonyOS 的 ArkUI 只有「HarmonyOS Sans + 自己 registerFont 注册的字体」，
 *    根本没有宋体/楷体/仿宋。硬列六个选项等于六个死控件。
 *
 * 🔴 为什么不用 font.getSystemFontList()：
 *    SDK 注释写得很清楚：「This API only takes effect on PCs/2-in-1 devices
 *    and returns an empty array on other devices」。手机上永远返回空。
 *    要用 @ohos.graphics.text 的 getSystemFontFullNamesByType(API 14+)。
 *
 * 做法：探测 → 按名字归类（衬线/无衬线）→ 只保留真有的。
 *   只剩一种（或者探测失败）时，调用方不要显示「字体」按钮，而不是给个点了没反应的入口。
 */
import { text } from '@kit.ArkGraphics2D';

export class ReaderFontItem {
  key: string = '';
  label: string = '';
  family: string = '';

  constructor(key: string, label: string, family: string) {
    this.key = key;
    this.label = label;
    this.family = family;
  }
}

/** 衬线（宋/楷/仿宋）类的名字特征 */
const SERIF_HINTS: string[] = ['serif', 'song', 'sung', 'kai', 'fangsong', '宋', '楷', '仿宋'];
/** 无衬线（黑体）类的名字特征 */
const SANS_HINTS: string[] = ['sans', 'hei', '黑'];
/** 这些是同一字族的字重/字形变体，不作为单独可选项 */
const VARIANT_HINTS: string[] = [
  'bold', 'italic', 'oblique', 'light', 'medium', 'regular',
  'thin', 'black', 'heavy', 'condensed', 'expanded', 'semi', 'extralight',
];

function lower(s: string): string {
  return s.toLowerCase();
}

function hit(name: string, hints: string[]): boolean {
  const n = lower(name);
  for (let i = 0; i < hints.length; i++) {
    if (n.indexOf(hints[i]) >= 0) {
      return true;
    }
  }
  return false;
}

function isVariant(name: string): boolean {
  return hit(name, VARIANT_HINTS);
}

/** 把系统字族名翻成用户看得懂的标签；认不出来的就用原名 */
function labelOf(name: string): string {
  if (hit(name, SERIF_HINTS)) {
    return '宋体（衬线）';
  }
  if (hit(name, SANS_HINTS)) {
    return '黑体';
  }
  return name;
}

/**
 * 探测本机可用的正文字体。
 * 结果第一项固定是「系统默认」（family 为空串，不设 fontFamily 就是这个），
 * 后面按名字归类去重。探测失败就只返回默认一项。
 */
export async function availableFonts(): Promise<ReaderFontItem[]> {
  const fallback: ReaderFontItem[] = [new ReaderFontItem('', '系统默认', '')];
  let names: string[] = [];
  try {
    names = await text.getSystemFontFullNamesByType(text.SystemFontType.ALL);
  } catch (e) {
    return fallback;
  }
  if (!names || names.length === 0) {
    return fallback;
  }

  const out: ReaderFontItem[] = [];
  const seenLabel: string[] = [];
  for (let i = 0; i < names.length; i++) {
    const name = names[i];
    if (!name || isVariant(name)) {
      continue;
    }
    // 中文字族优先：纯西文衬线字体拿来排中文同样是回退成黑体
    const label = labelOf(name);
    if (seenLabel.indexOf(label) >= 0) {
      continue;
    }
    seenLabel.push(label);
    out.push(new ReaderFontItem(name, label, name));
  }

  // 把「系统默认」放最前面，符合用户「先看原样」的习惯
  const result: ReaderFontItem[] = [new ReaderFontItem('', '系统默认', '')];
  for (let i = 0; i < out.length; i++) {
    result.push(out[i]);
  }
  if (result.length > 6) {
    return result.slice(0, 6);
  }
  return result;
}

/** 按 key 找一项；找不到就退回默认（不报错、不崩） */
export function pickFont(list: ReaderFontItem[], key: string): ReaderFontItem {
  for (let i = 0; i < list.length; i++) {
    if (list[i].key === key) {
      return list[i];
    }
  }
  return list.length > 0 ? list[0] : new ReaderFontItem('', '系统默认', '');
}
