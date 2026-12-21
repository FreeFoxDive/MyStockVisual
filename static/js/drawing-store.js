/* 账号配置与整组画线的版本化同步。每个作用域只用一条写队列，保存失败时保留本地草稿。 */
(function (root) {
  'use strict';
  class DrawingStore {
    constructor(symbol,period,user_id,changed,{url,key,label,normalize}) {
      this.resource={url,key,label,normalize};
      this.accountOnly=symbol==null && period==null;
      Object.assign(this,{symbol,period,user_id,changed,ready:false,tail:Promise.resolve()});
      this[key]=this.accountOnly ? {} : [];
    }
    async snapshot() {
      const {url,key,label}=this.resource;
      const query=this.accountOnly ? '' : '?'+new URLSearchParams({symbol:this.symbol,period:this.period});
      const response=await fetch(url+query);
      const data=await response.json();
      const value=data?.[key];
      const valid=this.accountOnly ? value && typeof value==='object' && !Array.isArray(value) : Array.isArray(value);
      if (!response.ok || !valid || this.user_id!==data.user_id ||
          (!this.accountOnly && (this.symbol!==data.symbol || this.period!==data.period)) ||
          !Number.isSafeInteger(data.revision) || data.revision<0)
        throw Error(data?.error || label+'的账号或数据版本不匹配');
      return data;
    }
    async read() {
      if (this.unsaved) return this;
      const {key,normalize}=this.resource, before=this.tail;
      const data=await this.snapshot();
      // 刷新期间又有编辑或其他页的新版本先返回时，丢弃旧响应。
      if (before!==this.tail || this.revision>data.revision) return this;
      this.revision=data.revision;
      this[key]=normalize ? data[key].map(normalize) : data[key];
      this.ready=true;
      this.onRead?.(data);
      return this;
    }
    async write(value) {
      const {url,key,label}=this.resource;
      const conflict='其他页面已修改'+label+'，请重新读取后再编辑';
      // 断网可能发生在提交之后。重发相同快照由服务端幂等处理。若有新编辑，
      // 只在服务端仍为旧版本或恰好保存了上次的内容时继续提交。
      if (this.uncertain && this.uncertain!==value) {
        const remote=await this.snapshot();
        if (remote.revision!==this.revision) {
          // 账号偏好为扁平字典，服务端可能重排键顺序。
          const same=this.accountOnly ?
            Object.keys(remote[key]).length===Object.keys(this.uncertain).length &&
            Object.entries(remote[key]).every(([k,v])=>this.uncertain[k]===v) :
            JSON.stringify(remote[key])===JSON.stringify(this.uncertain);
          if (!same) {
            this.conflict=conflict;
            return;
          }
          this.revision=remote.revision;
        }
      }
      const {symbol,period,user_id,revision}=this;
      this.uncertain=value;
      const response=await fetch(url,{method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({symbol,period,user_id,revision,[key]:value})});
      const data=await response.json().catch(()=>null);
      if (response.status===409) {
        this.conflict=data?.code==='user'?'登录账号已更换，无法保存原账号的'+label:conflict;
        return;
      }
      if (!response.ok || !Number.isSafeInteger(data?.revision) || data.revision<revision)
        throw Error(data?.error || label+'保存失败');
      this.uncertain=null;
      this.revision=data.revision;
    }
    save(value) {
      const {key,label}=this.resource;
      if (!this.ready || this.conflict) throw Error('请重新读取'+label);
      if ((!this.accountOnly && value.length>500) || new Blob([JSON.stringify(value)]).size>950000)
        throw Error(label+'已达到保存上限，原数据已保留');
      this[key]=value;
      this.unsaved=true;
      const task=this.tail.then(async()=>{
        if (this.conflict || (this.saveError && this.tail!==task)) return;
        try {
          await this.write(value);
          this.saveError=null;
          this.unsaved=!!this.conflict || this.tail!==task;
        } catch(e) {
          this.saveError=e.message || label+'保存失败';
          // 每次保存的都是完整快照，只为最后一个失败的任务提示重试。
          if (this.tail!==task) return;
        }
        this.changed?.(this);
      });
      this.tail=task;
      return task;
    }
    retry() {
      return this.saveError && !this.conflict ? this.save(this[this.resource.key]) : this.tail;
    }
  }
  if (typeof module!=='undefined') module.exports=DrawingStore;
  else root.DrawingStore=DrawingStore;
})(globalThis);
