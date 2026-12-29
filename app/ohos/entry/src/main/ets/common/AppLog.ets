/**
 * 轻量运行日志：内存环形缓冲，供设置页「导出日志」查看/复制。
 * 对齐 Android util/AppLog.kt 的意图——不用连电脑也能把手上的日志发出来。
 */
class AppLogClass {
  private lines: string[] = [];
  private max: number = 300;

  private stamp(): string {
    const d = new Date();
    const hh = d.getHours().toString().padStart(2, '0');
    const mi = d.getMinutes().toString().padStart(2, '0');
    const ss = d.getSeconds().toString().padStart(2, '0');
    return `${hh}:${mi}:${ss}`;
  }

  info(tag: string, msg: string): void {
    this.push(`[${this.stamp()}][${tag}] ${msg}`);
  }

  error(tag: string, msg: string): void {
    this.push(`[${this.stamp()}][${tag}][E] ${msg}`);
  }

  private push(line: string): void {
    this.lines.push(line);
    if (this.lines.length > this.max) {
      this.lines = this.lines.slice(this.lines.length - this.max);
    }
  }

  /** 最近 n 行 */
  tail(n: number): string[] {
    if (n >= this.lines.length) {
      return this.lines.slice();
    }
    return this.lines.slice(this.lines.length - n);
  }

  all(): string {
    return this.lines.join('\n');
  }

  count(): number {
    return this.lines.length;
  }
}

export const AppLog = new AppLogClass();
