'use strict';

// ================= 启动 =================

function switchView(name) {
  view = name;
  $('tab-contacts').setAttribute('aria-pressed', String(name === 'contacts'));
  $('tab-workflow').setAttribute('aria-pressed', String(name === 'workflow'));
  $('tab-bridge').setAttribute('aria-pressed', String(name === 'bridge'));
  render();
}

$('tab-contacts').addEventListener('click', () => switchView('contacts'));
$('tab-workflow').addEventListener('click', () => switchView('workflow'));
$('tab-bridge').addEventListener('click', () => switchView('bridge'));
routerEl.addEventListener('click', routerClick);
newDeptEl.addEventListener('click', openHarnessForm);
newFlowEl.addEventListener('click', openFlowForm);
bridgeToggleEl.addEventListener('click', bridgeToggleClick);
deleteEl.addEventListener('click', deleteAgentClick);
// "点遮罩＝取消"要按下、松开都在遮罩上才算：在输入框里按下、拖选文字、在遮罩上松开时，
// 浏览器把 click 派发到两者的公共祖先——正是遮罩——只看 click 落点会把拖选当成取消
let modalDownOnBackdrop = false;
modalEl.addEventListener('mousedown', (event) => { modalDownOnBackdrop = event.target === modalEl; });
modalEl.addEventListener('click', (event) => {
  const downOnBackdrop = modalDownOnBackdrop;
  modalDownOnBackdrop = false;
  if (event.target === modalEl && downOnBackdrop) closeModal();   // 按下、松开都在表单外的遮罩上：当取消
});
noticeEl.addEventListener('click', () => setNotice(''));

// 点名单里的一行：记下选中的是谁，右栏换成它的内容
for (const [container, which] of [[contactsEl, 'contacts'], [flowsEl, 'workflow'], [topicsEl, 'bridge']]) {
  container.addEventListener('click', (event) => {
    const row = event.target.closest('.row');
    if (!row || row.classList.contains('ghost')) return;   // 幽灵行还不是注册过的 agent：点了不选中
    picked[which] = row.dataset.pick;
    render();
  });
}

// 回到前台立刻要一次，不用等下一个 2 秒
document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });

readToken();
loadCollapsed();
render();
if (token) {   // 没有令牌就不轮询：render 已经把提示画上了
  poll();
  setInterval(poll, POLL_MS);
  setInterval(renderRefresh, 1000);
}
