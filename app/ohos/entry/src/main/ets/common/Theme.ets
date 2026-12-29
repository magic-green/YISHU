/**
 * 设计令牌：与 Android 端 res/values/colors.xml + themes.xml 一一对应。
 *
 * 🔴 这个文件存在的理由（2026-12-05 owner 反馈「鸿蒙版跟安卓版差得太远」）：
 *    之前鸿蒙端是凭印象写的配色（偏白、金色过亮、卡片纯白没有描边），
 *    和安卓「米黄羊皮纸 · 深褐墨字 · 琥珀铜金」完全不是一套。
 *    现在所有颜色、圆角、字号只从这里取，两个平台改一处两边对齐。
 */

// ── 底色（由浅到深：卡片 < 容器 < 页面）
export const BG_PAGE = '#EDE0C4';       // bg_page 页面底
export const BG_TINT = '#F2E6CB';       // bg_tint 容器 / 小标签底
export const BG_CARD = '#F8F0DB';       // bg_card 卡片
export const PARCHMENT_LIGHT = '#F6EDD6'; // 羊皮纸渐变中心
export const PARCHMENT_DARK = '#E2D0A8';  // 羊皮纸渐变四周

// ── 文字（由深到浅）
export const TEXT_PRIMARY = '#3B2E1B';   // 正文
export const TEXT_SECONDARY = '#6E5B3E'; // 次要
export const TEXT_HINT = '#6D5736';      // 提示 / 元信息
export const TEXT_ON_PRIMARY = '#FFF8E8';// 深底上的字

// ── 主色
export const WARM_PRIMARY = '#775220';      // 琥珀铜金（主操作、选中态）
export const WARM_PRIMARY_DARK = '#6E4A1E'; // 深褐（节标题、强调）
export const WARM_ACCENT = '#775220';       // 强调 / 引文
export const WARM_RED = '#9C3D38';          // 停止录音 / 危险
export const WARM_RED_DARK = '#8C3733';
export const WARM_SECTION = '#6E4A1E';      // 结构树「节」标题

// ── 线与状态
export const DIVIDER = '#D6C29A';
export const SUCCESS = '#37664C';
export const WARNING = '#775220';
export const GEAR_BG = '#4A3218';
export const GEAR_STROKE = '#B8935E';

// ── 卡片边界（2026-12-06）
// 🔴 卡片底 #F8F0DB 和页面羊皮纸渐变（#F6EDD6 ↔ #E2D0A8）几乎是同一个颜色，
//    不给边界时四五个板块糊成一整片，用户看不出「这里是一块、那里是一块」
//    （owner：「版面里不同的板块之间也看不到什么分界线，细节差得太远」）。
//    统一：1px 淡描边定轮廓 + 一层极淡暖褐投影给层次，不用重阴影。
export const CARD_STROKE = '#E6D6B2';   // 卡片描边：比 DIVIDER 淡一档，只用来「收边」
export const CARD_SHADOW = '#1A5C3D18'; // 卡片投影：#1A(10%) 暖褐，offsetY 2 / radius 8
export const SECTION_RULE = '#DCC9A2';  // 板块之间的细分隔线

// ── 图谱
export const GRAPH_NODE = '#775220';        // graph_node 无章节归属的节点
export const GRAPH_NODE_DIM = '#6D5736';    // graph_node_dim 选中时被淡化的节点
export const GRAPH_EDGE = '#66775220';      // graph_edge 连线（带 alpha 66）
export const GRAPH_EGO = '#775220';         // graph_ego 「我」这个节点
export const CHAPTER_COLORS: string[] = ['#775220', '#3F7A63', '#5A6BA8', '#B8873F', '#8B5A9E', '#6B8C3A']; // chapter_1..6

// ── 状态色（安卓 colors.xml 有、早先漏搬的三个）
export const PARA_SELECTED = '#33A6703C';   // para_selected 阅读器选中段落底（带 alpha 33）
export const RECORD_BUSY = '#775220';       // record_busy 录音进行中（按钮 tint / VAD 文案）

// ── 圆角
export const R_CARD = 18;
export const R_CARD_SM = 14;
export const R_CARD_LG = 20;
export const R_CHIP = 6;
export const R_PILL = 12;
export const R_NAV = 36;
export const R_PENDING = 10;
export const R_QUOTE = 8;

// ── 字号（对齐 Text.Title / Body / Caption / Meta / Quote / Nav）
export const FS_TITLE = 26;
export const FS_HEAD = 19;
export const FS_BODY = 17;
export const FS_BODY_LARGE = 19;
export const FS_CAPTION = 14;
export const FS_META = 13;
export const FS_QUOTE = 16;
export const FS_NAV = 12;
export const LINE_BODY = 1.45;

// ── 图标（矢量路径直接取自 Android drawable，两边同一套图形）
// 🔴 2026-12-06 起 UI 里不再用 Shape + Path().commands 画图标：
//    ArkUI 解析这套 pathData 时画不出小写弧线命令 a，布局盒 24vp、实际只渲染 8vp
//    一个小点（uitest dumpLayout 实测），底部导航图标小到看不清。
//    现在实际渲染走 resources/base/media/ic_*.svg（d 与 drawable 一字不差），
//    下面这三个常量保留作为「路径文本副本」，供对账与将来重新生成 SVG 使用。
export const IC_RECORD = 'M12,2a10,10 0 1,0 0,20a10,10 0 1,0 0,-20zM12,6.5a5.5,5.5 0 1,1 0,11a5.5,5.5 0 1,1 0,-11zM12,9.5a2.5,2.5 0 1,0 0,5a2.5,2.5 0 1,0 0,-5z';
export const IC_MEMORY = 'M12,1.5L15.2,8.8L22.5,12L15.2,15.2L12,22.5L8.8,15.2L1.5,12L8.8,8.8Z';
export const IC_DOC = 'M4,4h16v3H4zM4,10.5h16v3H4zM4,17h11v3H4z';
