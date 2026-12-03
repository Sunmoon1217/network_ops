// 「外部连接配置」admin 页：按 system 下拉的值动态显隐连接 / 认证 / Dify 参数区块。
// 字段与系统的映射要和 apps/core/admin.py 的 fieldsets 保持一致，两边同步改。
// change 页服务端已按实例系统渲染对应区块，本脚本在那些页面自然为空操作。
(function () {
    "use strict";

    // 字段名 → 只在这些 system 下显示；未列出的字段（system / instance / enabled / timeout / base_url）恒显示
    const FIELD_SYSTEMS = {
        region: ["aliyun"],
        endpoints: ["aliyun"],
        access_key_id: ["aliyun"],
        access_key_secret: ["aliyun"],
        auth_type: ["zabbix", "dify"],
        token: ["zabbix", "dify"],
        username: ["zabbix"],
        password: ["zabbix"],
        param_dataset_id: ["dify"],
        param_indexing_technique: ["dify"],
        param_process_mode: ["dify"],
        param_segment_separator: ["dify"],
        param_segment_max_tokens: ["dify"],
    };

    const apply = () => {
        const select = document.getElementById("id_system");
        if (!select) return;
        const system = select.value;
        document.querySelectorAll("fieldset.module").forEach((fieldset) => {
            let total = 0;
            let visible = 0;
            fieldset.querySelectorAll(".form-row").forEach((row) => {
                const fieldClass = Array.from(row.classList).find((name) => name.startsWith("field-"));
                const systems = fieldClass ? FIELD_SYSTEMS[fieldClass.slice("field-".length)] : undefined;
                const show = !systems || systems.includes(system);
                row.classList.toggle("hidden", !show);
                total += 1;
                if (show) visible += 1;
            });
            // 区块内可见行数为零时整块隐藏（autotask 的「认证」、非 dify 的「Dify 参数」等）
            fieldset.classList.toggle("hidden", total > 0 && visible === 0);
        });
    };

    document.addEventListener("DOMContentLoaded", () => {
        apply();
        const select = document.getElementById("id_system");
        if (select) select.addEventListener("change", apply);
    });
})();
