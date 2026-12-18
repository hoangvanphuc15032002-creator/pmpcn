/**
 * Enterprise NVR Management System - User Management Module (Super Admin Only)
 */

const UsersState = {
    page: 1,
    pageSize: 15,
    total: 0,
    totalPages: 1,
    searchTimer: null,
};

async function loadUsersData(showLoading = true, resetPage = false) {
    if (!hasRole([ROLES.SUPER_ADMIN])) return;
    if (resetPage) UsersState.page = 1;

    const tbody = document.getElementById('usersTableBody');
    if (showLoading && tbody) {
        tbody.innerHTML = `
            <tr>
                <td colspan="7" class="table-state-cell">
                    <i class="ph ph-spinner-gap animate-spin text-2xl ink-brand mb-2 block"></i>
                    <p class="text-sm ink-secondary">Đang tải danh sách người dùng...</p>
                </td>
            </tr>
        `;
    }

    try {
        const searchVal = (document.getElementById('userSearchInput')?.value || '').trim();
        let url = `/users/paged?page=${UsersState.page}&page_size=${UsersState.pageSize}`;
        if (searchVal) url += `&search=${encodeURIComponent(searchVal)}`;

        const data = await apiRequest(url);
        const users = Array.isArray(data) ? data : (data.items || []);
        AppState.users = users;
        UsersState.page = data.page || 1;
        UsersState.pageSize = data.page_size || UsersState.pageSize;
        UsersState.total = data.total ?? users.length;
        UsersState.totalPages = data.total_pages || 1;

        renderUsersTable(users);
        renderPaginationBar('usersPaginationBar', {
            page: UsersState.page,
            pageSize: UsersState.pageSize,
            total: UsersState.total,
            totalPages: UsersState.totalPages,
            itemLabel: 'tài khoản',
            pageSizeOptions: [10, 15, 30, 50],
            onPageChange: (nextPage) => {
                UsersState.page = nextPage;
                loadUsersData(false, false);
            },
            onPageSizeChange: (nextSize) => {
                UsersState.pageSize = nextSize;
                UsersState.page = 1;
                loadUsersData(false, false);
            },
        });
    } catch (err) {
        renderPaginationBar('usersPaginationBar', { total: 0 });
        if (tbody) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="7" class="table-state-cell ink-error">
                        <p class="text-sm">Lỗi tải người dùng: ${escapeHtml(err.message)}</p>
                    </td>
                </tr>
            `;
        }
    }
}

function filterUsersList() {
    clearTimeout(UsersState.searchTimer);
    UsersState.searchTimer = setTimeout(() => {
        loadUsersData(false, true);
    }, 250);
}

function renderUsersTable(users) {
    const tbody = document.getElementById('usersTableBody');
    if (!tbody) return;

    if (!users || users.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="7" class="table-state-cell">
                    Không có tài khoản nào trong hệ thống.
                </td>
            </tr>
        `;
        return;
    }

    tbody.innerHTML = users.map(u => {
        let roleBadge = '<span class="badge badge-neutral">USER</span>';
        if (u.role === 'SUPER_ADMIN') roleBadge = '<span class="badge badge-warning">SUPER ADMIN</span>';
        else if (u.role === 'ADMIN') roleBadge = '<span class="badge badge-info">ADMIN</span>';
        else if (u.role === 'MANAGER') roleBadge = '<span class="badge badge-online">MANAGER</span>';

        const statusBadge = u.is_active
            ? `<span class="badge badge-online">Hoạt động</span>`
            : `<span class="badge badge-offline">Đã khóa</span>`;

        const isSelf = AppState.currentUser && AppState.currentUser.id === u.id;
        const deleteBtn = !isSelf
            ? `<button type="button" data-user-id="${u.id}" data-username="${escapeHtml(u.username)}" onclick="deleteUser(Number(this.dataset.userId), this.dataset.username)" class="btn btn-danger btn-sm"><i class="ph ph-trash text-sm"></i><span>Xóa</span></button>`
            : `<span class="text-caption font-mono">Tài khoản hiện tại</span>`;

        return `
            <tr>
                <td class="font-mono text-[13px] ink-muted">#${u.id}</td>
                <td class="font-semibold ink-primary">${escapeHtml(u.username)}</td>
                <td class="ink-secondary">${escapeHtml(u.email)}</td>
                <td>${roleBadge}</td>
                <td>${statusBadge}</td>
                <td class="font-mono text-[13px] ink-secondary">${(parseServerDate(u.created_at) || new Date(u.created_at)).toLocaleDateString('vi-VN')}</td>
                <td class="text-right whitespace-nowrap">${deleteBtn}</td>
            </tr>
        `;
    }).join('');
}

function openUserModal() {
    if (!hasRole([ROLES.SUPER_ADMIN])) return;
    document.getElementById('formUser').reset();
    document.getElementById('modalUser').classList.remove('hidden');
}

function closeUserModal() {
    document.getElementById('modalUser').classList.add('hidden');
}

async function handleUserFormSubmit(event) {
    event.preventDefault();
    const username = document.getElementById('newUsername').value.trim();
    const email = document.getElementById('newEmail').value.trim();
    const password = document.getElementById('newPassword').value;
    const role = document.getElementById('newRole').value;

    const submitBtn = document.getElementById('btnSubmitUser');
    submitBtn.disabled = true;
    submitBtn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang tạo...</span>';

    try {
        await apiRequest('/users', {
            method: 'POST',
            body: JSON.stringify({ username, email, password, role })
        });

        showToast(`Tạo người dùng '${username}' thành công`);
        closeUserModal();
        loadUsersData();
    } catch (err) {
        const isLight = document.documentElement.classList.contains('light');
        Swal.fire({ icon: 'error', title: 'Lỗi tạo tài khoản', text: err.message, background: isLight ? '#ffffff' : '#101216', color: isLight ? '#111317' : '#f4f4f6' });
    } finally {
        submitBtn.disabled = false;
        submitBtn.innerHTML = '<span>Tạo Tài Khoản</span>';
    }
}

async function deleteUser(userId, username) {
    if (!hasRole([ROLES.SUPER_ADMIN])) return;
    const isLight = document.documentElement.classList.contains('light');

    const confirm = await Swal.fire({
        title: 'Xác nhận xóa tài khoản?',
        html: `Bạn có chắc muốn xóa người dùng <b>${escapeHtml(username)}</b>?`,
        icon: 'warning',
        showCancelButton: true,
        confirmButtonColor: '#f43f5e',
        cancelButtonColor: isLight ? '#64748b' : '#272b36',
        confirmButtonText: 'Đồng ý xóa',
        cancelButtonText: 'Hủy',
        background: isLight ? '#ffffff' : '#101216',
        color: isLight ? '#111317' : '#f4f4f6',
    });

    if (!confirm.isConfirmed) return;

    try {
        await apiRequest(`/users/${userId}`, { method: 'DELETE' });
        showToast('Đã xóa người dùng thành công');
        loadUsersData();
    } catch (err) {
        Swal.fire({ icon: 'error', title: 'Lỗi xóa', text: err.message, background: isLight ? '#ffffff' : '#101216', color: isLight ? '#111317' : '#f4f4f6' });
    }
}

