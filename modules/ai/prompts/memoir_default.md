<!--
调用场景：/api/ai/memoir/generate 回忆录生成的默认用户请求
调用函数：ai.router.memoir_generate()（当 custom_prompt 为空时使用）
输入：时间范围、人称、风格、字数、人生记忆文本
输出：格式化的回忆录创作请求
模板变量：{time_period} {person} {style} {word_count}
-->

请基于以下信息，为这位用户撰写一段回忆录：

时间范围：{time_period}
人称：{person}
风格：{style}
字数：约{word_count}字

请根据用户的人生记忆，创作一段富有文学性的回忆录文字。
