# 见素物流 · UI 改版记录（2026-12-11）

## 结果

业务前台（登录页 + 全部 Web 控制台页面）完成视觉改版，定稿方向 **「宣纸台账」**：纸白底、墨线、墨绿文字、印章红点睛，对应品牌「见素抱朴，少私寡欲」。

线上：`http://192.168.0.157:8010`（waitress，已重启生效）。
只改视觉层，页面结构、交互、确认闸、写接口全部未动。

## 三轮过程

1. **第一轮**（`e86e25f`）：自建登录页替换 Django admin 默认皮肤；顶栏加 Logo、当前导航分组高亮、下拉点空白收起；按钮/表格链接不换行、长表头吸顶；装箱说明默认收起。
2. **第二轮**（`cdd5772`）：整站换肤「货运台账」——墨绿顶栏 + 纸白 + 印章红。用户反馈「还是觉得做的不好看」，方向作废。
3. **第三轮定稿**（`876b361`，另含 `04e5806` 下拉菜单深色修复）：按品牌图形（草书「见素」+ 道家抱朴）改「宣纸台账」：
   - 去深色块：纸白底 `#f5f2e9` + 1px 墨线顶栏
   - 标题 KaiTi + 4px 印章红竖条；当前导航 2px 红下划线
   - 表格台账化：透明底、细墨线、发丝行线、吸顶、悬停浅墨，不铺白卡
   - 登录页：左宣纸品牌区（透明书法 Logo + 见素科技 + 楷体 slogan + 红印章），右表单
   - Logo/印章去白底转透明 PNG

用户验收：「可以了就这样」。

## 设计 token（详见 DESIGN.md）

| 用途 | 值 |
|---|---|
| 页面底 | `#f5f2e9` |
| 表面 | `#fffdf7` |
| 正文 | `#29352e` |
| 品牌墨绿 | `#3e4d45` |
| 强调/主按钮 | `#35594a` |
| 印章红 | `#a9362e` |
| 强线 | `#b7b1a2` |

字体：正文 `system-ui + Microsoft YaHei`；标题/品牌 `KaiTi`。

## 改动文件

- `static/app.css` — 全部视觉层
- `templates/admin/login.html` — 自建登录页（覆盖 `/admin/login/`）
- `templates/base.html` — 顶栏 Logo、favicon、导航分组高亮、下拉收起
- `templates/lingxing/pipeline.html` — 阶段状态点、快捷链接分组
- `templates/lingxing/packing.html` — 说明默认收起、bad-cell 变量
- `static/img/logo.png`、`seal.png`、`favicon.ico` — 透明品牌素材
- `DESIGN.md` — 规范同步

## 素材

`C:\Users\admin\Desktop\见素ui`：Logo 多尺寸、透明版、印章、品牌概念图、前后截图（`screenshots/after-*.png`）、README。

## 部署

```bash
uv run python manage.py collectstatic --noinput
# 重启 waitress：启动项 jiansu-logistics.lnk（0.0.0.0:8010）
```

## 待办

- `/admin/` Django 后台是否也换肤：未决
- 缺货/辅料体检跳转指引修改：仍待做（见 2026-12-10 backlog）
