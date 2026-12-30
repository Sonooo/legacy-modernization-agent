import { BadRequestException, Body, Controller, Delete, Get, Injectable, Module, NotFoundException, Param, Post, Put } from '@nestjs/common';
import { InjectModel, MongooseModule } from '@nestjs/mongoose';
import { isObjectIdOrHexString, Model, Schema } from 'mongoose';

const fields = __FIELDS__ as const;
const schema = new Schema(__SCHEMA__, { timestamps: true, strict: 'throw' });

@Injectable()
export class __NAME__Repository {
  constructor(@InjectModel('__NAME__') private readonly model: Model<any>) {}
  list() { return this.model.find().sort({ createdAt: -1 }).lean().exec(); }
  read(id: string) { return this.model.findById(id).lean().exec(); }
  create(values: Record<string, unknown>) { return this.model.create(values); }
  update(id: string, values: Record<string, unknown>) {
    return this.model.findByIdAndUpdate(id, { $set: values }, { new: true, runValidators: true }).lean().exec();
  }
  remove(id: string) { return this.model.findByIdAndDelete(id).lean().exec(); }
}

@Injectable()
export class __NAME__Service {
  constructor(private readonly repo: __NAME__Repository) {}
  private id(value: string) {
    if (!isObjectIdOrHexString(value)) throw new BadRequestException('Invalid ID');
    return value;
  }
  private async existing<T>(query: Promise<T>) {
    const item = await query;
    if (!item) throw new NotFoundException();
    return item;
  }
  private values(body: Record<string, unknown>) {
    if (!body || typeof body !== 'object' || Array.isArray(body) ||
        Object.keys(body).some(k => !Object.hasOwn(fields, k))) throw new BadRequestException('Unexpected field');
    for (const [key, field] of Object.entries(fields)) {
      const value = body[key];
      if (value === undefined && !field.required) continue;
      if (typeof value !== field.type.toLowerCase() ||
          (typeof value === 'string' && ((field.required && !value.trim()) || value.length > field.maxlength)) ||
          (typeof value === 'number' && !Number.isFinite(value))) throw new BadRequestException(key);
    }
    return body;
  }
  list() { return this.repo.list(); }
  read(id: string) { return this.existing(this.repo.read(this.id(id))); }
  create(body: Record<string, unknown>) { return this.repo.create(this.values(body)); }
  update(id: string, body: Record<string, unknown>) { return this.existing(this.repo.update(this.id(id), this.values(body))); }
  remove(id: string) { return this.existing(this.repo.remove(this.id(id))); }
}

@Controller('api/__PATH__')
export class __NAME__Controller {
  constructor(private readonly service: __NAME__Service) {}
  @Get() list() { return this.service.list(); }
  @Get(':id') get(@Param('id') id: string) { return this.service.read(id); }
  @Post() create(@Body() body: Record<string, unknown>) { return this.service.create(body); }
  @Put(':id') update(@Param('id') id: string, @Body() body: Record<string, unknown>) {
    return this.service.update(id, body);
  }
  @Delete(':id') remove(@Param('id') id: string) { return this.service.remove(id); }
}

@Module({
  imports: [MongooseModule.forFeature([{ name: '__NAME__', schema }])],
  controllers: [__NAME__Controller],
  providers: [__NAME__Service, __NAME__Repository],
})
export class __NAME__Module {}
