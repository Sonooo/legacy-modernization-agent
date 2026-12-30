test('__PATH__ HTTP create, list, update and delete', async () => {
  const { NestFactory } = require('@nestjs/core');
  const { Module } = require('@nestjs/common');
  const { __NAME__Controller, __NAME__Service, __NAME__Repository } = require('./dist/__PATH__.module.js');
  const id = '000000000000000000000001';
  let row;
  const repository = {
    list: async () => row ? [row] : [],
    read: async () => row,
    create: async values => row = { _id: id, ...values },
    update: async (_, values) => row = { _id: id, ...values },
    remove: async () => { const before = row; row = null; return before; }
  };
  class TestModule {}
  Module({controllers: [__NAME__Controller], providers: [
    __NAME__Service, {provide: __NAME__Repository, useValue: repository}
  ]})(TestModule);
  const app = await NestFactory.create(TestModule, {logger:false, abortOnError:false});
  try {
    await app.listen(0, '127.0.0.1');
    const url = await app.getUrl() + '/api/__PATH__';
    const send = (method, suffix, body) => fetch(url + suffix, {
      method, headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
    });
    assert.equal((await send('POST','',{_unexpected:true})).status, 400);
    assert.equal((await send('POST','',__SAMPLE__)).status, 201);
    assert.equal((await (await fetch(url)).json()).length, 1);
    assert.equal((await send('PUT','/'+id,__SAMPLE__)).status, 200);
    assert.equal((await send('DELETE','/'+id)).status, 200);
    assert.equal((await fetch(url+'/'+id)).status, 404);
  } finally {
    await app.close();
  }
});
