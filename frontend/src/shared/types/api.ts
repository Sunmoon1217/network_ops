
/** 登录/注册响应（注册与登录同形）：后端只回 id / username，其余字段可选 */
export interface LoginResponse {
    token: string
    user: UserInfo
}

export interface UserInfo {
    id: number
    username: string
    email?: string
    is_staff?: boolean
    /** 业务角色：normal 普通用户（只读）/ operator 操作员（可写） */
    role?: 'normal' | 'operator'
    /** 后端派生的写权限（超管恒为 true，不看 role）；前端据此隐藏写入口 */
    can_write?: boolean
    phone?: string
    avatar?: string
}

export interface RegisterPayload {
    username: string
    password: string
    email?: string
    phone?: string
}

export interface ChangePasswordPayload {
    old_password: string
    new_password: string
    confirm_password: string
}

/** 任务阶段（后端只读嵌套数组，随任务详情一起返回） */
export interface TaskStage {
    id: number
    stage_type: string
    stage_type_display: string
    status: string
    status_display: string
    error_message: string
    input_data: Record<string, any>
    output_data: Record<string, any>
    created_at: string
    started_at: string | null
    completed_at: string | null
    retry_count: number
}

/** 异步任务 */
export interface Task {
    id: number
    device: number
    device_hostname: string
    task_type: string
    task_type_display: string
    status: string
    status_display: string
    params: Record<string, any>
    result: Record<string, any> | null
    error_message: string
    progress: number
    created_at: string
    started_at: string | null
    completed_at: string | null
    stages: TaskStage[]
}

/** 失败任务聚合：同一「类型 + 目标 + 错误」合并，报次数与首末时间（周期任务排障用） */
export interface TaskFailureSummary {
    task_type: string
    task_type_display: string
    target_label: string
    error_message: string
    count: number
    first_at: string
    last_at: string
    duration_seconds: number
}

/** DRF 分页响应 */
export interface Paginated<T> {
    count: number
    next: string | null
    previous: string | null
    results: T[]
}

/** 设备下拉选项（设备接口每项至少含 id / hostname） */
export interface DeviceOption {
    id: number
    hostname: string
}
