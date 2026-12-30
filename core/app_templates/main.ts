import 'reflect-metadata';
import { Module } from '@nestjs/common';
import { NestFactory } from '@nestjs/core';
import { MongooseModule } from '@nestjs/mongoose';
__IMPORTS__

@Module({
  imports: [MongooseModule.forRoot(process.env.DATABASE || 'mongodb://127.0.0.1:27017/modernization_local'),
    __MODULES__],
})
export class AppModule {}

async function bootstrap() {
  const app = await NestFactory.create(AppModule);
  app.enableCors({ origin: process.env.FRONTEND_URL || 'http://localhost:3000' });
  await app.listen(Number(process.env.PORT || 8000), '127.0.0.1');
}
void bootstrap();
